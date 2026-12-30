"""Helpers used by the converted DAGs. Each mirrors what the Airflow operator or hook does."""
from __future__ import annotations

import os
import subprocess
import threading
from typing import Any, Optional

import dagster as dg


def run_shell(context: dg.AssetExecutionContext, command: str, env: Optional[dict[str, Any]] = None,
              cwd: Optional[str] = None, timeout: Optional[int] = None, xcom_json: bool = False, skip_on_exit_code: Any = (99,)) -> Any:
    """Run a BashOperator command with `bash -c`, as Airflow does. Returns the last line written to stdout, which is what
    Airflow pushes as the task's XCom (None when the command wrote nothing). An exit code in `skip_on_exit_code` (Airflow's default is 99)
    skips the task instead of failing it."""
    full_env = {**os.environ, **{k: str(v) for k, v in (env or {}).items()}}
    context.log.info(f"$ {command}")
    try:
        proc = subprocess.run(["bash", "-c", command], capture_output=True, text=True, env=full_env, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as e:           # Airflow raises AirflowTaskTimeout: the task fails
        raise dg.Failure(description=f"execution_timeout of {timeout} s exceeded", metadata={"command": command}) from e
    if proc.stdout:
        context.log.info(proc.stdout)
    skip_codes = [skip_on_exit_code] if isinstance(skip_on_exit_code, int) else list(skip_on_exit_code or [])
    if proc.returncode != 0 and proc.returncode in skip_codes:
        raise AirflowSkipException(f"command exited {proc.returncode}, which skips the task")
    if proc.returncode != 0:
        raise dg.Failure(description=f"command exited {proc.returncode}", metadata={"stderr": proc.stderr[-4000:], "command": command})
    lines = proc.stdout.splitlines() if proc.stdout else []
    last = lines[-1].rstrip() if lines else None
    if xcom_json and last is not None:                 # Airflow 3 stores the output as JSON when it parses as JSON (1 -> 1, '{"a": 1}' -> a dict)
        try:
            return json.loads(last)
        except ValueError:
            pass
    return last


def af_dbt_vars(text: Any) -> Any:
    """`--vars` after Jinja is rendered: dbt reads it as YAML (JSON is YAML), and the resource wants a dict."""
    import yaml
    v = yaml.safe_load(text) if isinstance(text, str) else text
    if not isinstance(v, dict):
        raise dg.Failure(description=f"--vars must be a YAML or JSON mapping, got {text!r}")
    return v


def af_dbt_command(context: dg.OpExecutionContext, project_dir: str, profiles_dir: Optional[str] = None, xcom_json: bool = False, env_vars: Optional[dict[str, Any]] = None, **run_kwargs: Any) -> Any:
    """A `dbt <command>` shell command run through the registry resource `dbt_command_resource` (DbtCommandResource.run), which raises dg.Failure on a non-zero exit.
    Returns the last line dbt wrote to stdout, which is what a BashOperator pushes as its XCom."""
    try:
        from dagster_community_components.resources.dbt_command_resource.component import DbtCommandResource
    except ImportError as e:
        raise dg.Failure(description="dagster-community-components (the registry's dbt_command_resource) is not installed in this code location; `dbt` must be on PATH too") from e
    res = DbtCommandResource(project_dir=project_dir, profiles_dir=profiles_dir)
    if "log" in inspect.signature(res.run).parameters:      # newer releases stream dbt's output to the run log
        run_kwargs["log"] = context.log
    context.log.info(f"dbt_command_resource: {run_kwargs}")
    out = res.run(env_vars={k: str(v) for k, v in (env_vars or {}).items()} or None, **run_kwargs)
    lines = (out.get("stdout") or "").splitlines()
    last = lines[-1].rstrip() if lines else None
    if xcom_json and last is not None:
        try:
            return json.loads(last)
        except ValueError:
            pass
    return last


import collections.abc as _abc
import contextvars
import datetime as _dt
import inspect
import json
import logging
import re
import types
import uuid as _uuid_mod

_MISSING = object()
_AF_CTX: contextvars.ContextVar = contextvars.ContextVar("airflow_context", default=None)


class _DagRunView(types.SimpleNamespace):
    """`dag_run` as templates and callables see it. Airflow 2 prints a DagRun as `<DagRun dag @ logical date: run id, state:running, queued_at: None. externally triggered: False>`
    (a template such as `{{ dag_run }}` renders that text); Airflow 3 passes a plain data object, whose repr is the namespace's."""

    def __repr__(self):
        if AF_RT_MAJOR >= 3:
            return super().__repr__()
        queued = None if self.run_type == "manual" else self.queued_at
        return f"<DagRun {self.dag_id} @ {self.logical_date}: {self.run_id}, state:{self.state}, queued_at: {queued}. externally triggered: {self.external_trigger}>"


class _TaskInstance:
    """The part of Airflow's TaskInstance converted callables and templates use. Anything else raises."""

    def __init__(self, dag_id, task_id, run_id, try_number, upstream, context=None, keys=None):
        self.dag_id, self.task_id, self.run_id, self.try_number, self._up = dag_id, task_id, run_id, try_number, upstream
        self._dg_run_id = run_id                             # Dagster's run id (event lookups); `run_id` is replaced by the Airflow-style id in af_context
        self._ctx, self._keys = context, keys or {}
        self._rv = _MISSING
        self._xdag = {}                                      # {(dag id, task id): asset key path}: other converted DAGs' return values this step may pull (see af_context)
        self.state = "running"                               # a callback adapter sets it ('running', 'success', 'failed', 'up_for_retry') before calling the callback
        self.map_index = -1                                  # Airflow's value for a task that is not mapped; a mapped op sets its index (see af_context)

    @property
    def id(self):
        """Airflow's task instance id (a UUID): stable for the same task, run and map index here."""
        return _uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, f"airflow-ti/{self.dag_id}/{self.task_id}/{self.run_id}/{self.map_index}")

    def xcom_pull(self, task_ids=None, dag_id=None, key="return_value", include_prior_dates=False, map_indexes=None, default=None):
        if task_ids is None:
            return self._pull_any(dag_id, key, include_prior_dates, map_indexes, default)
        if map_indexes is not None and key == "return_value" and dag_id in (None, self.dag_id) and not include_prior_dates:
            ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
            idxs = [map_indexes] if isinstance(map_indexes, int) else list(map_indexes)
            out = []
            for i in ids:                                    # Airflow 3: one value per (task id, map index), task-major; a mapped task's collected values are the list over its instances
                seq = self._up.get(i)
                for m in idxs:
                    v = seq[m] if isinstance(seq, (list, tuple)) and -len(seq) <= m < len(seq) else None
                    out.append(default if v is None else v)
            return out[0] if isinstance(task_ids, str) and isinstance(map_indexes, int) else _pulled(out)
        if map_indexes is not None:
            raise NotImplementedError("xcom_pull with map_indexes of another DAG, a prior run or a pushed key is not mirrored")
        if dag_id not in (None, self.dag_id) or include_prior_dates:
            # another DAG's value, or a PRIOR run's: in Dagster that is the latest materialization of the asset that task became. A value pushed under a key is metadata on it;
            # the DAG's own return value cannot be read this way (load that asset as an input instead), so it stays loud.
            ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
            if key == "return_value" and dag_id not in (None, self.dag_id) and all((dag_id, i) in self._xdag for i in ids):
                vals = [self._pull_asset_value(self._xdag[(dag_id, i)], dag_id, i) for i in ids]      # the other DAG's asset: the value its latest run returned
                return vals[0] if isinstance(task_ids, str) else _pulled(vals)
            if key == "return_value":
                raise NotImplementedError("xcom_pull of another DAG's (or a prior run's) return value: declare that asset as an input (deps / AssetIn) or use context.instance to load it; only values pushed under a key (asset metadata) are mirrored")
            vals = [self._pull_latest(dag_id or self.dag_id, i, key, default) for i in ids]
            return vals[0] if isinstance(task_ids, str) else vals
        ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
        if key != "return_value":                            # a value another task pushed under a key: read from its materialization metadata
            vals = [self._pull_key(i, key, default) for i in ids]
            return vals[0] if isinstance(task_ids, str) else vals
        vals = []
        for i in ids:
            if i not in self._up:          # Airflow returns None for a task id it does not know (often a TaskGroup prefix left out)
                self._warn(i)
            vals.append(self._up.get(i, default))
        return vals[0] if isinstance(task_ids, str) else _pulled(vals)

    def _pull_any(self, dag_id, key, include_prior_dates, map_indexes, default):
        """`xcom_pull(key=...)` with no task id: Airflow reads that key from any task of this DAG run and returns the value pushed last. The tasks that ran before this one are wired in, so the
        candidates are their return values (key `return_value`) or the values they pushed under the key; the one pushed last (latest materialization) wins. Another DAG, a prior run or a mapped
        task has no counterpart here and stays loud."""
        if dag_id not in (None, self.dag_id) or include_prior_dates or map_indexes is not None:
            raise NotImplementedError("xcom_pull without task_ids from another DAG, a prior run or a mapped task is not mirrored: name the task")
        if key == "return_value":
            found = [(i, v) for i, v in self._up.items() if v is not None]
            if len(found) > 1:
                raise NotImplementedError(f"xcom_pull without task_ids: several upstream tasks returned a value ({sorted(i for i, _ in found)}) and Airflow returns the one pushed last, which is not recorded here: name the task")
            return found[0][1] if found else default
        best = None
        for i, ak in self._keys.items():
            if self._ctx is None or ak is None:
                continue
            records = self._ctx.instance.get_event_records(
                dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(ak)), limit=50, ascending=False)
            for r in records:
                md = r.asset_materialization.metadata
                if r.event_log_entry.run_id == self._dg_run_id and key in md:
                    ordered = md.get(key + _ORDER_SUFFIX)
                    value = json.loads(ordered.value) if ordered is not None else md[key].value
                    if best is None or r.event_log_entry.timestamp > best[0]:
                        best = (r.event_log_entry.timestamp, value)
                    break
        return best[1] if best else default

    def _pull_asset_value(self, key, dag_id, task_id):
        """The value of another converted DAG's task: its asset's latest materialization, loaded through the IO manager that stored it (a missing one fails, naming the asset)."""
        ak = dg.AssetKey(key)
        rec = self._ctx.instance.get_latest_materialization_event(ak)
        if rec is None:
            raise dg.Failure(description=f"xcom_pull(dag_id={dag_id!r}, task_ids={task_id!r}): the asset {ak.to_user_string()} that task became has never been materialized, so there is no return value "
                                         "to read (Airflow would return None). Materialize it first, or make this DAG depend on it.")
        out = dg.build_output_context(step_key=rec.step_key or "xdag", name="result", asset_key=ak, run_id=rec.run_id)
        return self._ctx.resources.io_manager.load_input(dg.build_input_context(asset_key=ak, upstream_output=out))

    def _pull_latest(self, dag_id, task_id, key, default):
        """the metadata `key` on the latest materialization (any run) of the asset (dag_id, task_id) became (default key path: [dag_id, task_id]); None when it was never materialized, as Airflow returns None."""
        asset_key = (self._keys.get(task_id) if dag_id == self.dag_id else None) or [dag_id, task_id]
        rec = self._ctx.instance.get_latest_materialization_event(dg.AssetKey(asset_key)) if self._ctx is not None else None
        mat = rec.asset_materialization if rec is not None else None
        if mat is not None and key in mat.metadata:
            ordered = mat.metadata.get(key + _ORDER_SUFFIX)
            return json.loads(ordered.value) if ordered is not None else mat.metadata[key].value
        return default

    def _warn(self, task_id):
        if getattr(self._ctx, "log", None) is not None:
            self._ctx.log.warning(f"xcom_pull of {task_id!r}: no such upstream task in this DAG run, so None was returned (as Airflow does). "
                                  "If the task is in a task group, its id starts with the group id.")

    def _pull_key(self, task_id, key, default):
        asset_key = self._keys.get(task_id)
        if asset_key is None or self._ctx is None:
            self._warn(task_id)
            return default
        records = self._ctx.instance.get_event_records(
            dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(asset_key)), limit=50, ascending=False)
        for r in records:
            if r.event_log_entry.run_id == self._dg_run_id and key in r.asset_materialization.metadata:
                ordered = r.asset_materialization.metadata.get(key + _ORDER_SUFFIX)
                return json.loads(ordered.value) if ordered is not None else r.asset_materialization.metadata[key].value
        return default

    def xcom_push(self, key, value=None, **_):
        """A value pushed under a key becomes metadata on this asset's materialization (a return value is the asset's value)."""
        if key == "return_value":                            # the task's value: kept, and used when the callable itself returns nothing (or, for a sensor, only the done flag)
            self._rv = value
            return
        try:
            json.dumps(value)
        except TypeError as e:
            raise dg.Failure(description=f"xcom_push of {key!r}: the value is not JSON-serializable ({e})") from e
        meta = dg.MetadataValue.json(value) if isinstance(value, (dict, list)) else value
        out = {key: meta}
        if _has_dict(value):                                 # Dagster stores a JSON metadata value with its keys sorted: the pushed order is kept in a text copy that a pull reads back
            out[key + _ORDER_SUFFIX] = dg.MetadataValue.text(json.dumps(value))
        self._ctx.add_output_metadata(out)


NEVER_EXPIRE = _dt.timedelta.max      # Airflow 3.4's retention sentinel for the task / asset state stores: the shim keeps state until it is deleted whatever the retention


_ORDER_SUFFIX = "::order"


def _has_dict(value):
    return isinstance(value, dict) or (isinstance(value, (list, tuple)) and any(_has_dict(x) for x in value))


class _TaskStateStore:
    """Airflow 3.4's `task_state_store` (key/value state of ONE task instance, kept across its retries): a JSON file per (dag, task, run, map_index) under AIRFLOW_TASK_STATE_DIR
    (default: <tempdir>/af_task_state). Values must be JSON. A plain-Python shim: Dagster has no per-step key/value store (asset metadata is the nearest durable record)."""

    def __init__(self, dag_id, task_id, run_id, map_index):
        import tempfile
        d = os.environ.get("AIRFLOW_TASK_STATE_DIR") or os.path.join(tempfile.gettempdir(), "af_task_state")
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{dag_id}__{task_id}__{run_id}__{map_index}")
        self._path = os.path.join(d, name + ".json")

    def _load(self):
        try:
            with open(self._path) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def _save(self, data):
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        with open(self._path, "w") as f:
            json.dump(data, f)

    def get(self, key, default=None):
        return self._load().get(key, default)

    def set(self, key, value, retention=None):
        """`retention` (a timedelta or NEVER_EXPIRE) is accepted and not applied: the file stays until it is deleted (the state of one run id is not read by any other run)."""
        json.dumps(value)                                  # Airflow stores JSON: a value that is not JSON fails there too
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key):
        data = self._load()
        data.pop(key, None)
        self._save(data)

    def clear(self):
        self._save({})

    async def aget(self, key, default=None):               # the async forms of an `async def` task (Airflow 3.4): the same file, no real I/O wait
        return self.get(key, default)

    async def aset(self, key, value, retention=None):
        self.set(key, value, retention)

    async def adelete(self, key):
        self.delete(key)

    async def aclear(self):
        self.clear()


class BaseNotifier:
    """Airflow's `BaseNotifier` (a callable object whose `notify(context)` is called with the callback context), as a plain class: a notifier subclass copied from the DAG file runs unchanged.
    Airflow also renders the notifier's `template_fields` against the context first; that is not mirrored."""
    template_fields = ()

    def __init__(self, *args, **kwargs):
        pass

    def notify(self, context):
        raise NotImplementedError

    def __call__(self, *args):
        self.notify(args[-1])


def af_dag_callbacks(context, dag_id, state, fns, first_task=None):
    """Run a DAG's `on_success_callback` / `on_failure_callback` functions from a Dagster run-status sensor, with the context dict Airflow hands them (the parts a Dagster run can supply:
    dag, dag_id, run_id, dag_run (run_id, dag_id, state, conf, logical_date), logical_date, execution_date, ds, ts, params, conf, reason, exception = the run failure message). Not provided:
    task_instance / ti are supplied for Airflow 2 DAGs only (a namespace for the DAG's first task: task_id, state, run_id; an Airflow 2 DAG callback has one), and a DAG callback has none in Airflow 3; the DAG object's own attributes are not provided."""
    run = context.dagster_run
    ld = None
    try:
        tag = (run.tags or {}).get("airflow/logical_date")
        ld = _dt.datetime.fromisoformat(tag) if tag else _dt.datetime.fromtimestamp(context.instance.get_run_record_by_id(run.run_id).create_timestamp.timestamp(), tz=_dt.timezone.utc)
    except Exception:                                    # noqa: BLE001
        ld = _dt.datetime.now(_dt.timezone.utc)
    dag_run = types.SimpleNamespace(run_id=run.run_id, dag_id=dag_id, state=state, conf={}, logical_date=ld, execution_date=ld)
    ctx = {"dag": types.SimpleNamespace(dag_id=dag_id), "dag_id": dag_id, "run_id": run.run_id, "dag_run": dag_run, "logical_date": ld, "execution_date": ld,
           "ds": ld.astimezone(_dt.timezone.utc).strftime("%Y-%m-%d"), "ts": ld.isoformat(), "params": {}, "conf": {},
           "reason": "success" if state == "success" else "task_failure", "exception": None if state == "success" else getattr(context.dagster_event, "message", None)}
    if AF_RT_MAJOR < 3 and first_task:                    # Airflow 2 builds a DAG callback's context from the run's first task instance, so `context["ti"]` / `context["task_instance"]` exist there (Airflow 3 passes none)
        ti = types.SimpleNamespace(task_id=first_task, dag_id=dag_id, run_id=run.run_id, state="success" if state == "success" else "failed", try_number=1, map_index=-1,
                                   xcom_pull=lambda *a, **k: None, xcom_push=lambda *a, **k: None)
        ctx["ti"] = ctx["task_instance"] = ti
    for fn in fns:
        fn(ctx)


class _AssetStateStore:
    """Airflow 3.4's `asset_state_store[asset]` (key/value state kept ON THE ASSET across runs, e.g. a watermark): a JSON file per asset (its URI, else its name) under AIRFLOW_ASSET_STATE_DIR
    (default: <tempdir>/af_asset_state). Same `get`/`set`/`delete`/`clear` as the task store. A plain-Python shim: Dagster has no per-asset key/value store (the nearest durable records are the
    asset's materialization metadata, or a resource you back with a database); point AIRFLOW_ASSET_STATE_DIR at durable storage to keep the state between deployments."""

    def __getitem__(self, asset):
        import tempfile
        d = os.environ.get("AIRFLOW_ASSET_STATE_DIR") or os.path.join(tempfile.gettempdir(), "af_asset_state")
        ref = asset if isinstance(asset, str) else (getattr(asset, "uri", None) or getattr(asset, "name", None) or str(asset))
        store = _TaskStateStore.__new__(_TaskStateStore)
        store._path = os.path.join(d, re.sub(r"[^A-Za-z0-9_.-]", "_", ref) + ".json")
        return store


AF_ISO_DT = False          # set when the runtime is written: Airflow before 2.8 prints datetimes in templates with a T (2026-07-02T05:00:00+00:00)
AF_RT_MAJOR = 2          # the Airflow major version of the converted DAGs (written by convert_ir.py): Airflow 2's xcom_pull of several tasks / indexes returns a lazy sequence, Airflow 3's a list


class LazySelectSequence(list):
    """What Airflow 2's `ti.xcom_pull` returns for several task ids or map indexes: a read-only lazy sequence that prints as `LazySelectSequence([n items])`."""

    def __repr__(self):
        return f"LazySelectSequence([{len(self)} item{'' if len(self) == 1 else 's'}])"

    __str__ = __repr__


def _pulled(vals):
    return LazySelectSequence(vals) if AF_RT_MAJOR < 3 else vals


class _PDate(_dt.datetime):
    """The dates of an Airflow context are pendulum DateTimes: a datetime plus the helpers templates and callables use (`data_interval_end.in_timezone("Asia/Seoul")`, `.to_date_string()`, `.add(days=1)`, `.start_of("month")`)."""

    @classmethod
    def _of(cls, x):
        return cls(x.year, x.month, x.day, x.hour, x.minute, x.second, x.microsecond, x.tzinfo)

    def in_timezone(self, tz):
        import zoneinfo
        return self._of(self.astimezone(zoneinfo.ZoneInfo(tz) if isinstance(tz, str) else tz))

    in_tz = in_timezone

    def to_date_string(self):
        return self.strftime("%Y-%m-%d")

    def to_datetime_string(self):
        return self.strftime("%Y-%m-%d %H:%M:%S")

    def to_iso8601_string(self):
        return self.isoformat()

    @property
    def int_timestamp(self):
        return int(self.timestamp())

    def add(self, years=0, months=0, weeks=0, days=0, hours=0, minutes=0, seconds=0, microseconds=0):
        from dateutil.relativedelta import relativedelta
        return self._of(self + relativedelta(years=years, months=months, weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds, microseconds=microseconds))

    def subtract(self, **kw):
        return self.add(**{k: -v for k, v in kw.items()})

    def start_of(self, unit):
        order = ["year", "month", "day", "hour", "minute", "second"]
        reset = {"month": 1, "day": 1, "hour": 0, "minute": 0, "second": 0}
        return self._of(self.replace(microsecond=0, **{k: reset[k] for k in order[order.index(unit) + 1:]}))

    def end_of(self, unit):
        from dateutil.relativedelta import relativedelta
        nxt = self.start_of(unit) + relativedelta(**{unit + "s": 1})
        return self._of(nxt - _dt.timedelta(microseconds=1))


class _IsoDatetime(_PDate):
    def __str__(self):
        return self.isoformat()


def _iso(x):
    if not isinstance(x, _dt.datetime):
        return x
    return (_IsoDatetime if AF_ISO_DT else _PDate)._of(x)


def days_ago(n, hour=0, minute=0, second=0, microsecond=0):
    """`airflow.utils.dates.days_ago` (Airflow 2): midnight UTC today, n days back, at the given time of day; a timezone-aware datetime, as pendulum's `today('UTC').add(days=-n)`."""
    today = _dt.datetime.now(_dt.timezone.utc).replace(hour=hour, minute=minute, second=second, microsecond=microsecond)
    return _iso(today - _dt.timedelta(days=n))


dates = types.SimpleNamespace(days_ago=days_ago)        # `from airflow.utils import dates`


class _DagShim:
    """The `dag` of the Airflow context: its id and `following_schedule(dttm)` for a plain cron schedule (the next time the cron expression fires after dttm, in UTC); any other schedule raises."""

    def __init__(self, dag_id, schedule=None):
        self.dag_id = dag_id
        self._schedule = schedule or {}

    def __repr__(self):                                  # what the context's `dag` printed before it had methods (a SimpleNamespace)
        return f"namespace(dag_id={self.dag_id!r})"

    def __eq__(self, other):
        return isinstance(other, _DagShim) and other.dag_id == self.dag_id

    __hash__ = None

    def following_schedule(self, dttm):
        cron = self._schedule.get("cron")
        if not cron:
            raise NotImplementedError("dag.following_schedule: the DAG's schedule is not a plain cron expression the converter carried, so the next run time is not known here")
        from croniter import croniter
        import zoneinfo
        tz = zoneinfo.ZoneInfo(self._schedule.get("timezone") or "UTC")
        base = dttm if dttm.tzinfo is not None else dttm.replace(tzinfo=_dt.timezone.utc)
        return _iso(croniter(cron, base.astimezone(tz)).get_next(_dt.datetime).astimezone(_dt.timezone.utc))


class _TaskShim:
    """The `task` of the Airflow context: its ids, and `render_template(content, context)`, which renders a string (or each string in a list, tuple, set or dict) with the runtime's Jinja environment."""

    def __init__(self, task_id, dag_id, params=None):
        self.task_id, self.dag_id = task_id, dag_id
        self.params = dict(params or {})
        self.python_callable = None                     # set by call_with_context for a callable converted with af_keep_source

    def render_template(self, content, context=None, jinja_env=None, seen_oids=None):
        ctx = context if context is not None else (_AF_CTX.get() or {})
        if isinstance(content, str):
            return render(ctx, content) if ("{{" in content or "{%" in content or "{#" in content) else content
        if isinstance(content, (list, tuple, set)):
            return type(content)(self.render_template(x, ctx) for x in content)
        if isinstance(content, dict):
            return {k: self.render_template(v, ctx) for k, v in content.items()}
        return content


_AF_LOG: contextvars.ContextVar = contextvars.ContextVar("airflow_task_log", default=None)


class _TaskLogHandler(logging.Handler):
    """Airflow's `airflow.task` logger is the task log; here it is the step's Dagster log (the step that called af_context last in this thread)."""

    def emit(self, record):
        log = _AF_LOG.get()
        if log is not None:
            try:
                log.log(record.levelno, record.getMessage())
            except Exception:                            # noqa: BLE001  the step that set this log has ended (its instance is gone): drop the line
                _AF_LOG.set(None)


class _ModuleLogHandler(logging.Handler):
    """A task's own `logging.getLogger(__name__)` lines are in Airflow's task log too (the root logger carries the task handler there); here they go to the running step's Dagster log. Dagster's own loggers and `airflow.*`
    (already routed) are skipped; outside a step a warning still reaches stderr, as Python's last-resort handler would."""

    _busy = threading.local()

    def emit(self, record):
        if record.name.split(".")[0] in ("dagster", "dagster_shared", "airflow", "asyncio", "sqlalchemy", "alembic"):
            return
        if getattr(self._busy, "on", False):             # writing the step's log can itself log (the event store): never recurse into it
            return
        self._busy.on = True
        try:
            log = _AF_LOG.get() or dg.OpExecutionContext.get().log
            log.log(record.levelno, record.getMessage())
        except Exception:                                # noqa: BLE001  no step is running (or its instance is gone)
            if record.levelno >= logging.WARNING:
                logging.lastResort.handle(record)
        finally:
            self._busy.on = False


def _route_task_logger(context):
    lg = logging.getLogger("airflow.task")
    if not any(isinstance(h, _TaskLogHandler) for h in lg.handlers):
        lg.addHandler(_TaskLogHandler())
        lg.setLevel(logging.INFO)                        # Airflow's task logger logs INFO and up
    _AF_LOG.set(getattr(context, "log", None))


def _route_module_loggers():
    root = logging.getLogger()
    if not any(isinstance(h, _ModuleLogHandler) for h in root.handlers):
        root.addHandler(_ModuleLogHandler())
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)                  # Airflow's root logger logs INFO and up


_route_module_loggers()


def _prev_success(context, run):
    """The previous successful run of this job, as Airflow's prev_*_success context members: the data interval it covered and when it started and ended (None when there was none)."""
    out = {}
    try:
        inst = context.instance
        rec = inst.get_run_record_by_id(run.run_id)
        prev = inst.get_run_records(dg.RunsFilter(job_name=run.job_name, statuses=[dg.DagsterRunStatus.SUCCESS], created_before=rec.create_timestamp), limit=1)
        if prev:
            p, tags = prev[0], dict(prev[0].dagster_run.tags or {})
            utc = _dt.timezone.utc
            lo = _dt.datetime.fromisoformat(tags["airflow/logical_date"]) if tags.get("airflow/logical_date") else p.create_timestamp
            hi = _dt.datetime.fromisoformat(tags["airflow/data_interval_end"]) if tags.get("airflow/data_interval_end") else lo
            out = {"start": _iso(lo.astimezone(utc)), "end": _iso(hi.astimezone(utc)),
                   "started": _iso(p.start_time and _dt.datetime.fromtimestamp(p.start_time, tz=utc)), "ended": _iso(p.end_time and _dt.datetime.fromtimestamp(p.end_time, tz=utc))}
    except Exception:                                    # noqa: BLE001  no instance or run record (a bare context)
        pass
    return out


class _Context(dict):
    """Airflow's task `Context` is a mapping, not a dict; the same here (it is a dict underneath, so `**context` and `context['ti']` work, and a call trace can tell it from a plain dict)."""


def af_context(context, dag_id, task_id, params, upstream, keys=None, xdag=None):
    """Rebuild the Airflow task context from the Dagster run. The logical date comes from run tags that airflow_schedule sets;
    a run without them (a manual run) uses the current time, as Airflow does for a manual trigger. ds is the UTC date of the
    logical date."""
    run = getattr(context, "run", None)
    tags = dict(getattr(run, "tags", None) or {})
    utc = _dt.timezone.utc
    window = None                                        # a time-partitioned run: the verified templating pattern takes ds and the interval from the partition's window
    try:
        if context.has_partition_key:
            window = context.partition_time_window
    except Exception:                                    # noqa: BLE001  not a time partition (static or dynamic keys), or an op context without one
        window = None
    if tags.get("airflow/logical_date"):                 # a scheduled run carries Airflow's own logical date
        ld = _dt.datetime.fromisoformat(tags["airflow/logical_date"])
    elif window is not None:
        ld = window.start
    else:
        ld = None                                        # a manual run: Airflow's logical date is the moment the run started, the same for every task of the run
        try:
            ld = _dt.datetime.fromtimestamp(context.instance.get_run_record_by_id(run.run_id).create_timestamp.timestamp(), tz=utc)
        except Exception:                                # noqa: BLE001  no instance or run record (a bare context)
            ld = _dt.datetime.now(utc)
    if tags.get("airflow/data_interval_end"):
        de = _dt.datetime.fromisoformat(tags["airflow/data_interval_end"])
    else:
        de = window.end if window is not None else ld
    ld, de = ld.astimezone(utc), de.astimezone(utc)
    ds = ld.strftime("%Y-%m-%d")
    nxt = _dt.datetime.fromisoformat(tags["airflow/next_logical_date"]).astimezone(utc) if tags.get("airflow/next_logical_date") else (de if de != ld else ld)
    prv = _dt.datetime.fromisoformat(tags["airflow/prev_logical_date"]).astimezone(utc) if tags.get("airflow/prev_logical_date") else None
    if prv is None and window is None and not tags.get("airflow/logical_date") and "dagster/from_automation_condition" not in tags:
        prv = ld                                         # a manually triggered run (Airflow: external_trigger): the "previous" date is the logical date itself, as `prev_ds` / `prev_execution_date` give
    one = _dt.timedelta(days=1)
    ra = _dt.datetime.fromisoformat(tags["airflow/run_after"]).astimezone(utc) if tags.get("airflow/run_after") else de      # when the run became due: the tick of a schedule, the end of the window of a partition, the moment of a manual run (= its logical date)
    if window is not None and not tags.get("airflow/run_after"):
        ra = max(window.end.astimezone(utc), ld)
    prev_ok = _prev_success(context, run)
    conf = json.loads(tags.get("airflow/conf", "{}"))
    run_id = run.run_id if run is not None else context.run_id        # context.run_id is deprecated in current Dagster
    started = db_id = None
    try:
        rec_ = context.instance.get_run_record_by_id(run.run_id)
        started, db_id = rec_.create_timestamp, rec_.storage_id         # `dag_run.id` is Airflow's DagRun primary key: the run record's storage id is the same kind of counter (1 for the first run of a fresh instance)
    except Exception:                                    # noqa: BLE001
        pass
    started = (started or _dt.datetime.now(utc)).astimezone(utc)
    run_type = "scheduled" if tags.get("airflow/logical_date") else ("asset_triggered" if "dagster/from_automation_condition" in tags else "manual")
    _route_task_logger(context)
    ti = _TaskInstance(dag_id, task_id, run_id, getattr(context, "retry_number", 0) + 1, upstream, context, keys)
    ti._xdag = xdag or {}
    af_run_id = tags.get("airflow/run_id") or f"{'scheduled' if tags.get('airflow/logical_date') else 'manual'}__{ld.isoformat()}"      # Airflow's `<run type>__<logical date>`; Dagster's own id stays the key for event lookups
    ti.run_id = af_run_id
    try:                                                 # a dynamically mapped op: the mapping key is `i<index>` (see the fan-out op), which is Airflow's map_index
        mk = context.get_mapping_key() if hasattr(context, "get_mapping_key") else None
        if mk and re.fullmatch(r"i\d+", mk):
            ti.map_index = int(mk[1:])
    except Exception:                                    # noqa: BLE001  an asset context has no mapping key
        pass
    pkey = pdate = None                                  # the Dagster partition of this run (the key is Dagster's format, the date the window start)
    try:
        if context.has_partition_key:
            pkey = context.partition_key
            pdate = context.partition_time_window.start
    except Exception:                                    # noqa: BLE001
        pass
    if pkey is None:
        pkey = tags.get("airflow/partition_key")           # a run launched for a partition key the producer records itself
    return _Context({"ds": ds, "ds_nodash": ds.replace("-", ""), "ts": ld.isoformat(), "ts_nodash": ld.strftime("%Y%m%dT%H%M%S"),
            "logical_date": _iso(ld), "execution_date": _iso(ld), "data_interval_start": _iso(ld), "data_interval_end": _iso(de),
            "run_id": af_run_id, "params": {k: v for k, v in dict(params or {}).items() if k not in ("__macros__", "__schedule__")}, "conf": conf, **dict((params or {}).get("__macros__") or {}),
            "next_execution_date": _iso(nxt), "next_ds": nxt.strftime("%Y-%m-%d"), "next_ds_nodash": nxt.strftime("%Y%m%d"),
            "prev_execution_date": _iso(prv), "prev_ds": prv.strftime("%Y-%m-%d") if prv else None, "prev_ds_nodash": prv.strftime("%Y%m%d") if prv else None,
            "tomorrow_ds": (ld + one).strftime("%Y-%m-%d"), "tomorrow_ds_nodash": (ld + one).strftime("%Y%m%d"),
            "yesterday_ds": (ld - one).strftime("%Y-%m-%d"), "yesterday_ds_nodash": (ld - one).strftime("%Y%m%d"),
            "ts_nodash_with_tz": ld.strftime("%Y%m%dT%H%M%S%z"), "task_instance_key_str": f"{dag_id}__{task_id}__{ld.strftime('%Y%m%d')}", "prev_data_interval_start_success": prev_ok.get("start"), "prev_data_interval_end_success": prev_ok.get("end"),
            "prev_start_date_success": prev_ok.get("started"), "prev_end_date_success": prev_ok.get("ended"),
            "dag": _DagShim(dag_id, (params or {}).get("__schedule__")), "task": _TaskShim(task_id, dag_id, params), "test_mode": False, "ti": ti, "task_instance": ti,
            "dag_run": _DagRunView(id=db_id, state="running", run_id=af_run_id, conf=conf, logical_date=ld, execution_date=ld, dag_id=dag_id, partition_key=pkey, partition_date=pdate,
                                             run_after=_iso(ra), data_interval_start=_iso(ld), data_interval_end=_iso(de), start_date=_iso(started), end_date=None, queued_at=_iso(started), clear_number=0,
                                             run_type=run_type, external_trigger=run_type == "manual"),
            "partition_key": pkey, "outlet_events": _OutletEvents(context), "inlet_events": _InletEvents(context),
            "triggering_asset_events": (_te := _TriggeringEvents(context, dag_id)), "triggering_dataset_events": _te,
            "task_state_store": _TaskStateStore(dag_id, task_id, run_id, ti.map_index), "asset_state_store": _AssetStateStore(),
            "var": _VarNamespace(), "conn": _ConnNamespace()})


def af_keep_source(fn, name, source, file, lineno):
    """A copy of the converted function that answers `inspect.getsource`, `getsourcelines`, `__name__` and `__code__.co_filename` / `co_firstlineno` like the ORIGINAL function: the original source text is
    registered with `linecache` under the original file name (at the original's line numbers; callables of one file share the entry), and the code object is re-labelled with that file, line and name. The body is the
    converted function's own (the converter may have changed it, e.g. a shimmed import), so the text `inspect` returns is the original's, not necessarily what runs. `task.python_callable` is this copy."""
    import linecache
    import types
    new_lines = source.splitlines(True)
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"
    have = linecache.cache.get(file)
    lines = list(have[2]) if have and have[1] is None else []              # every callable of one file shares the file's entry (text at its own line numbers)
    lines += ["\n"] * (lineno - 1 + len(new_lines) - len(lines))
    lines[lineno - 1:lineno - 1 + len(new_lines)] = new_lines
    linecache.cache[file] = (len("".join(lines)), None, lines, file)      # mtime None: linecache.checkcache leaves it alone, even when a file of that name exists
    code = fn.__code__.replace(co_filename=file, co_firstlineno=lineno, co_name=name, co_qualname=name)
    new = types.FunctionType(code, fn.__globals__, name, fn.__defaults__, fn.__closure__)
    new.__kwdefaults__ = fn.__kwdefaults__
    new.__annotations__ = dict(fn.__annotations__)
    new.__doc__ = fn.__doc__
    new._af_callable = new
    return new


def call_with_context(fn, args, kwargs, ctx):
    """PythonOperator's rule: context is merged under op_kwargs; a **kwargs callable gets everything, otherwise only the
    parameters it names (and that op_args did not already fill)."""
    sig = inspect.signature(fn)
    merged = {**ctx, **kwargs}
    if "context" in sig.parameters and "context" not in kwargs:          # a callable that takes the whole context dict (`def f(context)`): the same dict `get_current_context()` returns
        merged["context"] = ctx
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        call_kwargs = merged
    else:
        bound = set(sig.bind_partial(*args).arguments)
        call_kwargs = {k: merged[k] for k, p in sig.parameters.items()
                       if k in merged and k not in bound and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)}
    kept = getattr(fn, "_af_callable", None)
    if kept is not None and ctx.get("task") is not None:             # `task.python_callable`: the function carrying the original source (functools.wraps copies the marker through timeout / sync wrappers)
        ctx["task"].python_callable = kept
    token = _AF_CTX.set(ctx)
    try:
        result = fn(*args, **call_kwargs)
        if inspect.isgenerator(result):                      # a task that yields Metadata(asset, extra) and may return a value
            value = None
            try:
                while True:
                    item = next(result)
                    if isinstance(item, Metadata) and "outlet_events" in ctx:
                        ctx["outlet_events"][item.asset].extra.update(item.extra)
            except StopIteration as stop:
                value = stop.value
            result = value
        if "outlet_events" in ctx:
            ctx["outlet_events"].flush()
        rv = getattr(ctx.get("ti"), "_rv", _MISSING)
        if rv is not _MISSING:                              # ti.xcom_push(key="return_value", ...) inside the callable
            if isinstance(result, bool):
                result = PokeReturnValue(result, rv)
            elif result is None:
                result = rv
        return result
    finally:
        _AF_CTX.reset(token)
        _AF_LOG.set(None)                                # the step's log is not the task logger's target any more


def get_current_context():
    ctx = _AF_CTX.get()
    if ctx is None:
        raise RuntimeError("get_current_context() called outside a converted task")
    return ctx


class AirflowRuntimeError(Exception):
    """airflow.sdk.exceptions.AirflowRuntimeError (Airflow 3's task SDK): the error a missing Variable or Connection raises."""


class _AfCrit:
    """One `Model.column == value` / `Model.column.in_([...])` criterion, as `session.query(Variable).filter(...)` hands it over."""

    def __init__(self, col, op, val):
        self.col, self.op, self.val = col, op, val


class _AfColumn:
    """A model column on the Variable / Connection shims: a class-level `Variable.key == "x"` builds a criterion, an instance reads its own value."""

    def __init__(self, name=None):
        self.name = name

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, obj, owner=None):
        return self if obj is None else obj.__dict__.get(self.name)

    def __eq__(self, other):
        return _AfCrit(self.name, "eq", other)

    __hash__ = object.__hash__

    def in_(self, values):
        return _AfCrit(self.name, "in", list(values))


class Variable:
    """Airflow Variables from the environment (AIRFLOW_VAR_<KEY>), which is what Airflow's own environment backend reads. `session.query(Variable)` (see Session below) reads through `Variable.get`."""

    key = _AfColumn()
    val = _AfColumn()

    def __init__(self, key=None, val=None, description=None):
        self.key, self.val, self.description = key, val, description

    def get_val(self):
        return self.val

    @classmethod
    def get(cls, key, default_var=_MISSING, deserialize_json=False, default=_MISSING):
        v = _secrets_backend_value("get_variable", key)           # a secrets backend named by AIRFLOW__SECRETS__BACKEND is asked first, as Airflow does
        if v is None:
            v = os.environ.get("AIRFLOW_VAR_" + key.upper())
        if v is not None and deserialize_json and AF_RT_MAJOR >= 3:
            try:
                return json.loads(v)
            except ValueError:
                v = None                       # Airflow 3's task SDK logs "Unable to retrieve variable from secrets backend" for a value that is not JSON and goes on as if the variable were missing
        if v is None:
            d = default if default is not _MISSING else default_var
            if d is _MISSING:
                if AF_RT_MAJOR >= 3:
                    raise AirflowRuntimeError(f"VARIABLE_NOT_FOUND: {{'key': {key!r}}}")      # what Airflow 3's task SDK raises for a missing Variable
                raise KeyError(f"Variable {key} does not exist")
            return d
        return json.loads(v) if deserialize_json else v

    @classmethod
    def set(cls, *a, **k):
        raise NotImplementedError("Variable.set is not mirrored")


def _ds_add(ds, days):
    return (_dt.datetime.strptime(ds, "%Y-%m-%d") + _dt.timedelta(days=days)).strftime("%Y-%m-%d")


def _ds_format(ds, input_format, output_format):
    return _dt.datetime.strptime(str(ds), input_format).strftime(output_format)


def _ds_format_locale(ds, input_format, output_format, locale=None):
    """Airflow's macros.ds_format_locale: needs `babel` (pip install babel), as Airflow does."""
    from babel.dates import format_date
    return format_date(_dt.datetime.strptime(str(ds), input_format), format=output_format, locale=locale)


def _lazy_macro_modules():
    out = {}
    for name in ("yaml", "dateutil"):                  # macros.yaml / macros.dateutil: present when the package is installed (Airflow ships both)
        try:
            out[name] = __import__(name)
        except ImportError:
            pass
    if "dateutil" in out:
        import dateutil.parser, dateutil.relativedelta, dateutil.tz  # noqa: E401,F401
    return out


class _VarValue:
    def __getattr__(self, key):
        v = os.environ.get("AIRFLOW_VAR_" + key.upper())
        if v is None:
            raise KeyError(f"Variable {key} does not exist")
        return v


class _VarJson:
    def __getattr__(self, key):
        return json.loads(getattr(_VarValue(), key))


class _VarNamespace:
    """`{{ var.value.x }}` and `{{ var.json.x }}`: Airflow Variables from AIRFLOW_VAR_<KEY>, as Variable.get reads them."""
    value = _VarValue()
    json = _VarJson()


def render(ctx, text):
    """Render an Airflow-style Jinja template: sandboxed, strict about undefined names, with the ds/ts filters and ds macros."""
    import jinja2
    from jinja2.sandbox import SandboxedEnvironment
    env = SandboxedEnvironment(undefined=jinja2.StrictUndefined, extensions=["jinja2.ext.do"], cache_size=0)
    env.filters.update({"ds": lambda v: v.strftime("%Y-%m-%d"), "ds_nodash": lambda v: v.strftime("%Y%m%d"),
                        "ts": lambda v: v.isoformat(), "ts_nodash": lambda v: v.strftime("%Y%m%dT%H%M%S")})
    import random as _random
    import time as _time
    import uuid as _uuid
    macros = types.SimpleNamespace(ds_add=_ds_add, ds_format=_ds_format, ds_format_locale=_ds_format_locale, datetime=_dt.datetime, timedelta=_dt.timedelta,
                                   json=json, time=_time, uuid=_uuid, random=_random, **_lazy_macro_modules())
    return env.from_string(text).render(**{"var": _VarNamespace(), **ctx}, macros=macros)


def af_continuous(context, job_name):
    """ContinuousTimetable: a new run as soon as the last one ends. Requests a run of the job when none is queued or in progress, otherwise skips the tick."""
    active = context.instance.get_runs(dg.RunsFilter(job_name=job_name, statuses=[dg.DagsterRunStatus.QUEUED, dg.DagsterRunStatus.NOT_STARTED, dg.DagsterRunStatus.STARTING,
                                                                                  dg.DagsterRunStatus.STARTED, dg.DagsterRunStatus.CANCELING]), limit=1)
    if active:
        return dg.SkipReason(f"run {active[0].run_id[:8]} of {job_name} is still in progress")
    return dg.RunRequest(tags={"airflow/run_after": _dt.datetime.now(_dt.timezone.utc).isoformat()})


def af_kafka_watcher(context, name, asset_key, topics, apply_function=None, apply_args=(), apply_kwargs=None, kafka_config_id="kafka_default", poll_timeout=1, commit_offset=True,
                     max_messages=100):
    """An `AssetWatcher` on the Kafka provider's `AwaitMessageTrigger` (what `MessageQueueTrigger("kafka://...")` resolves to): consume the topics with confluent-kafka (the client the provider
    uses, the connection's extras are the consumer config), pass each message to `apply_function` (a dotted path, imported now; no function: every message counts) and, for a truthy result,
    record an asset event on the watched asset. The eager condition of the DAG's tasks then runs the DAG, one run per evaluation that saw events."""
    import importlib
    try:
        from confluent_kafka import Consumer
    except ImportError:
        return dg.SkipReason("confluent-kafka is not installed (pip install confluent-kafka): the Kafka watcher cannot poll")
    fn = None
    if apply_function:
        mod_, _, attr_ = str(apply_function).rpartition(".")
        try:
            fn = getattr(importlib.import_module(mod_), attr_)
        except (ImportError, AttributeError) as e:
            raise RuntimeError(f"the watcher's apply_function {apply_function!r} cannot be imported ({e}): put the module on the code location's path") from e
    conf = dict(Connection.get(kafka_config_id).extra_dejson)
    conf.setdefault("group.id", "dagster_" + name)
    conf["enable.auto.commit"] = False
    consumer = Consumer(conf)
    events = []
    try:
        consumer.subscribe(list(topics))
        msgs = consumer.consume(num_messages=max_messages, timeout=poll_timeout) or []
        for m in msgs:
            if m.error():
                raise RuntimeError(f"Kafka error on {topics}: {m.error()}")
            payload = fn(m, *(apply_args or ()), **(apply_kwargs or {})) if fn else m.value()
            if payload:
                events.append(dg.AssetMaterialization(asset_key=dg.AssetKey(asset_key), metadata={"topic": str(m.topic()), "partition": int(m.partition()), "offset": int(m.offset()),
                                                                                                  "payload": str(payload)[:500]}))
        if commit_offset and msgs:
            consumer.commit(asynchronous=False)
    finally:
        consumer.close()
    if not events:
        return dg.SkipReason(f"no message on {list(topics)} that apply_function accepts")
    return dg.SensorResult(asset_events=events)


def af_paused_by_failures(instance, job_name, limit):
    """max_consecutive_failed_dag_runs: True when the job's last `limit` finished runs all failed."""
    done = instance.get_runs(dg.RunsFilter(job_name=job_name, statuses=[dg.DagsterRunStatus.SUCCESS, dg.DagsterRunStatus.FAILURE, dg.DagsterRunStatus.CANCELED]), limit=limit)
    return len(done) == limit and all(r.status == dg.DagsterRunStatus.FAILURE for r in done)


def airflow_interval_sensor(name, job, interval_seconds, start, semantics):
    """A fixed-interval schedule that is not a cron one (e.g. every 365 days and 6 hours), the way Airflow's DeltaDataIntervalTimetable / DeltaTriggerTimetable fire it: at the
    boundaries start + n x interval. Each evaluation requests the latest boundary that has passed and no run has been requested for (the run key dedupes), carrying the logical date
    as run tags: the interval's start for "data_interval" (runs after the interval ends, n >= 1), the boundary itself for "trigger" (n >= 0)."""
    start_dt = _dt.datetime.fromisoformat(start)
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=_dt.timezone.utc)
    step = _dt.timedelta(seconds=interval_seconds)

    @dg.sensor(name=name, job=job, minimum_interval_seconds=60)
    def interval_sensor(context):
        now = _dt.datetime.now(_dt.timezone.utc)
        n = int((now - start_dt) // step)
        if n < (1 if semantics == "data_interval" else 0):
            return dg.SkipReason(f"the first run is due at {(start_dt + step * (1 if semantics == 'data_interval' else 0)).isoformat()}")
        boundary = start_dt + step * n
        if context.cursor == boundary.isoformat():
            return dg.SkipReason(f"the run for {boundary.isoformat()} was requested")
        utc = _dt.timezone.utc
        logical = boundary - step if semantics == "data_interval" else boundary
        tags = {"airflow/logical_date": logical.astimezone(utc).isoformat(), "airflow/data_interval_end": boundary.astimezone(utc).isoformat(),
                "airflow/run_after": boundary.astimezone(utc).isoformat(), "airflow/prev_logical_date": (logical - step).astimezone(utc).isoformat(),
                "airflow/next_logical_date": (logical + step).astimezone(utc).isoformat()}
        context.update_cursor(boundary.isoformat())
        return dg.RunRequest(run_key=boundary.isoformat(), tags=tags)

    return interval_sensor


def airflow_schedule(name, job, cron, tz, semantics, max_failed=0):
    """A cron schedule whose runs carry the Airflow logical date as tags. semantics: "trigger" (Airflow 3: logical date = the tick)
    or "data_interval" (Airflow 2: the run covers the interval that ended at the tick, so the logical date is the previous tick)."""
    if semantics == "data_interval":
        try:
            from croniter import croniter       # not a Dagster dependency: the project must install it (converted_requirements.txt lists it)
        except ImportError as e:
            raise ImportError("Airflow 2 data-interval schedules need the `croniter` package") from e

    try:
        from croniter import croniter
    except ImportError:
        croniter = None                         # only the next/prev macros need it outside data-interval schedules

    def execution_fn(ctx):
        if max_failed and af_paused_by_failures(ctx.instance, job.name, max_failed):
            return dg.SkipReason(f"paused: the last {max_failed} runs of {job.name} all failed (max_consecutive_failed_dag_runs); a successful run resumes the schedule")
        tick = ctx.scheduled_execution_time
        logical = croniter(cron, tick).get_prev(_dt.datetime) if semantics == "data_interval" else tick
        utc = _dt.timezone.utc
        tags = {"airflow/logical_date": logical.astimezone(utc).isoformat(), "airflow/data_interval_end": tick.astimezone(utc).isoformat(), "airflow/run_after": tick.astimezone(utc).isoformat()}
        if croniter is not None:                # the schedule's previous and next logical dates (the prev_ds / next_ds macros)
            tags["airflow/prev_logical_date"] = croniter(cron, logical).get_prev(_dt.datetime).astimezone(utc).isoformat()
            tags["airflow/next_logical_date"] = (tick if semantics == "data_interval" else croniter(cron, tick).get_next(_dt.datetime)).astimezone(utc).isoformat()
        return dg.RunRequest(tags=tags)

    return dg.ScheduleDefinition(name=name, job=job, cron_schedule=cron, execution_timezone=tz, execution_fn=execution_fn)


def copy_into_sql(*, table, stage, file_format, schema=None, prefix=None, files=None, pattern=None, copy_options=None, validation_mode=None):
    """The COPY INTO statement exactly as Airflow's CopyFromExternalStageToSnowflakeOperator builds it."""
    enclose = lambda p: "'" + p.replace("'", "''") + "'"
    into = f"{schema}.{table}" if schema else table
    return f"""
        COPY INTO {into}
             FROM  @{stage}/{prefix or ""}
        {"FILES=(" + ",".join(map(enclose, files)) + ")" if files else ""}
        {"PATTERN=" + enclose(pattern) if pattern else ""}
        FILE_FORMAT={file_format}
        {copy_options or ""}
        {validation_mode or ""}
        """


def snowflake_run(context, conn_id, overrides, statements, split=False):
    """Run SQL on the Snowflake connection `conn_id` (a SnowflakeResource attaches a SnowflakeConnection).

    The operator's warehouse/database/role/schema override the connection's: they become USE statements for the session.
    """
    import io

    use = [f"USE {k.upper()} {overrides[k]}" for k in ("role", "warehouse", "database") if overrides.get(k)]
    if overrides.get("schema"):
        use.append(f"USE SCHEMA {overrides['schema']}")
    stmts: list[str] = []
    for text in statements:
        if split:
            from snowflake.connector.util_text import split_statements
            stmts += [s for s, _ in split_statements(io.StringIO(text)) if s.strip()]
        else:
            stmts.append(text)
    with getattr(context.resources, conn_id).get_connection() as conn:
        cur = conn.cursor()
        for stmt in [*use, *stmts]:
            cur.execute(stmt)


class S3Hook:
    """Compatibility shim for the commonly used part of Airflow's S3Hook, so callables that use it can be copied unchanged.

    Calls boto the way the Airflow hook does. It uses the default AWS credential chain; the connection id is recorded only
    (a callable constructs the hook itself, so it cannot reach a Dagster resource). Anything not mirrored raises
    NotImplementedError instead of behaving differently.
    """

    def __init__(self, aws_conn_id: Optional[str] = "aws_default", **kwargs: Any) -> None:
        if kwargs:
            raise NotImplementedError(f"S3Hook arguments not mirrored: {sorted(kwargs)}")
        self.aws_conn_id = aws_conn_id
        self._client: Any = None

    def get_conn(self) -> Any:
        if self._client is None:
            from dagster_aws.s3 import S3Resource
            self._client = S3Resource().get_client()
        return self._client

    @staticmethod
    def _unsupported(**flags: Any) -> None:
        bad = [k for k, v in flags.items() if v]
        if bad:
            raise NotImplementedError(f"S3Hook option(s) not mirrored: {bad}")

    def check_for_key(self, key: str, bucket_name: Optional[str] = None) -> bool:
        bucket_name, key = s3_bucket_key(bucket_name, key)
        return _s3_head(self.get_conn(), bucket_name, key)

    def load_file(self, filename: Any, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                  encrypt: bool = False, gzip: bool = False, acl_policy: Optional[str] = None) -> None:
        self._unsupported(encrypt=encrypt, gzip=gzip, acl_policy=acl_policy)
        s3_upload_file(self.get_conn(), str(filename), *s3_bucket_key(bucket_name, key), replace)

    def load_bytes(self, bytes_data: bytes, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                   encrypt: bool = False, acl_policy: Optional[str] = None) -> None:
        import io
        self._unsupported(encrypt=encrypt, acl_policy=acl_policy)
        bucket_name, key = s3_bucket_key(bucket_name, key)
        if not replace and _s3_head(self.get_conn(), bucket_name, key):
            raise ValueError(f"The key {key} already exists.")
        self.get_conn().upload_fileobj(io.BytesIO(bytes_data), bucket_name, key, ExtraArgs={}, Config=_transfer_config())

    def load_string(self, string_data: str, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                    encrypt: bool = False, encoding: Optional[str] = None, acl_policy: Optional[str] = None,
                    compression: Optional[str] = None) -> None:
        self._unsupported(compression=compression)
        self.load_bytes(string_data.encode(encoding or "utf-8"), key, bucket_name, replace, encrypt, acl_policy)

    def read_key(self, key: str, bucket_name: Optional[str] = None) -> str:
        raise NotImplementedError("S3Hook.read_key uses boto's resource API and is not mirrored")

    def list_keys(self, bucket_name: Optional[str] = None, prefix: str = "", delimiter: str = "", **kwargs: Any) -> list[str]:
        self._unsupported(**kwargs)
        return s3_list_keys(self.get_conn(), bucket_name, prefix, delimiter or None)

    def delete_objects(self, bucket: str, keys: Any) -> None:
        s3_delete_keys(self.get_conn(), bucket, keys)

    def copy_object(self, source_bucket_key: str, dest_bucket_key: str, source_bucket_name: Optional[str] = None,
                    dest_bucket_name: Optional[str] = None, **kwargs: Any) -> Any:
        self._unsupported(**kwargs)
        return s3_copy_object(self.get_conn(), source_bucket_key, dest_bucket_key, source_bucket_name, dest_bucket_name)


def s3_bucket_key(bucket: Optional[str], key: str) -> tuple[str, str]:
    """S3Hook.get_s3_bucket_key: a full s3:// url may carry the bucket."""
    if bucket is None:
        if not key.startswith("s3://"):
            raise ValueError(f"bucket name missing for key {key!r}")
        rest = key[len("s3://"):]
        b, _, k = rest.partition("/")
        return b, k
    return bucket, key


def s3_list_keys(client: Any, bucket: str, prefix: Optional[str] = None, delimiter: Optional[str] = None) -> list[str]:
    """S3Hook.list_keys without wildcard or date filters: the same paginate call, returning the keys."""
    params = {"Bucket": bucket, "Prefix": prefix or "", "Delimiter": delimiter or "",
              "PaginationConfig": {"PageSize": None, "MaxItems": None}, "StartAfter": ""}
    keys: list[str] = []
    for page in client.get_paginator("list_objects_v2").paginate(**params):
        keys += [o["Key"] for o in page.get("Contents", [])]
    return keys


def _s3_head(client: Any, bucket: str, key: str) -> bool:
    """S3Hook.head_object: True if present, False on HTTP 404, otherwise raise."""
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except client.exceptions.ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            return False
        raise


def _transfer_config() -> Any:
    from boto3.s3.transfer import TransferConfig
    return TransferConfig()


def s3_copy_object(client: Any, source_key: str, dest_key: str, source_bucket: Optional[str] = None,
                   dest_bucket: Optional[str] = None) -> Any:
    """S3Hook.copy_object with the operator defaults (ACL private)."""
    dbucket, dkey = s3_bucket_key(dest_bucket, dest_key)
    sbucket, skey = s3_bucket_key(source_bucket, source_key)
    return client.copy_object(Bucket=dbucket, Key=dkey, CopySource={"Bucket": sbucket, "Key": skey, "VersionId": None}, ACL="private")


def s3_delete_keys(client: Any, bucket: str, keys: Any) -> None:
    """S3DeleteObjectsOperator with explicit keys: delete in chunks of 1000, raise on any error."""
    keys = [keys] if isinstance(keys, str) else list(keys or [])
    for i in range(0, len(keys), 1000):
        resp = client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})
        if "Errors" in resp:
            raise dg.Failure(description=f"errors deleting: {[e['Key'] for e in resp['Errors']]}")


def s3_create_object(client: Any, bucket: Any, key: str, data: Any, replace: bool, encoding: Any = None) -> None:
    """S3CreateObjectOperator without compression/encrypt/acl: S3Hook.load_string for text, load_bytes for bytes."""
    b, k = s3_bucket_key(bucket, key)
    if not replace and _s3_head(client, b, k):
        raise ValueError(f"The key {k} already exists.")
    body = data.encode(encoding or "utf-8") if isinstance(data, str) else data
    client.put_object(Bucket=b, Key=k, Body=body)


def s3_upload_file(client: Any, filename: str, bucket: str, key: str, replace: bool) -> None:
    """LocalFilesystemToS3Operator without gzip/encrypt/acl (S3Hook.load_file)."""
    b, k = s3_bucket_key(bucket, key)
    if not replace and _s3_head(client, b, k):
        raise ValueError(f"The key {k} already exists.")
    client.upload_file(str(filename), b, k, ExtraArgs={}, Config=_transfer_config())

def item_key(item):
    """Partition key for one mapped item: a short string is used as it is, a small value is its JSON, anything longer a digest."""
    if isinstance(item, str) and len(item) <= 120 and not item.startswith(("json:", "sha1:")):
        return item
    text = json.dumps(item, sort_keys=True, default=str)
    if len(text) <= 120:
        return "json:" + text
    import hashlib
    return "sha1:" + hashlib.sha1(text.encode()).hexdigest()


def decode_item(key, items):
    """The item a partition key stands for, found again in the list the producer returned."""
    for item in items:
        if item_key(item) == key:
            return item
    raise dg.Failure(description=f"partition {key!r} is not among the items the producer returned (it may have run again with a different list)")


def item_keys(items):
    if not isinstance(items, (list, tuple)):
        raise dg.Failure(description=f"expected a list of items to map over, got {type(items).__name__}")
    return list(dict.fromkeys(item_key(i) for i in items))          # identical items collapse into one partition


def fan_out(context, asset_event, partitions_name):
    """After the producer ran: register each item as a dynamic partition and request one run per item."""
    meta = asset_event.dagster_event.event_specific_data.materialization.metadata.get("airflow/map_keys")
    keys = list(meta.value) if meta is not None else []
    if not keys:
        return dg.SkipReason("the producer returned no items")
    existing = set(context.instance.get_dynamic_partitions(partitions_name))
    new = [k for k in keys if k not in existing]
    if new:
        context.instance.add_dynamic_partitions(partitions_name, new)
    return [dg.RunRequest(run_key=f"{asset_event.run_id}:{k}", partition_key=k) for k in keys]

class Skipped:
    """A task Airflow would have skipped. `hard` skips everything downstream whatever its trigger rule (a short-circuit's default)."""

    def __init__(self, hard=False):
        self.hard = hard

    def __repr__(self):
        return "Skipped"


class PartialSkip(list):
    """The collected values of a mapped task some of whose instances were skipped (the values of the others): for a downstream's trigger rule the mapped task is skipped, the value is still the plain list."""


def af_collect(context, items):
    items = list(items)
    if not items:
        return af_skip(context, False)                   # Airflow skips a mapped task that expands to nothing
    if any(isinstance(i, Skipped) for i in items):
        context.add_output_metadata({"airflow/skipped_instances": sum(isinstance(i, Skipped) for i in items)})
        return PartialSkip(i for i in items if not isinstance(i, Skipped))
    return items


class Failed:
    """A task that failed (after its retries). The run is failed at the end; steps whose trigger rule allows it still run."""

    def __init__(self, error=""):
        self.error = error

    def __repr__(self):
        return f"Failed({self.error})"


class UpstreamFailed:
    """A task that did not run because an upstream task failed (Airflow's `upstream_failed`)."""

    def __repr__(self):
        return "UpstreamFailed"


class _Branch:
    """What a branch task chose: the task ids (or task group ids) to follow. The value IS what the callable returned (a str or a list), so the asset's value, metadata and the IO manager see exactly Airflow's XCom."""

    @property
    def selected(self):
        return [str(self)] if isinstance(self, str) else list(self)

    def selects(self, task_id):
        return any(task_id == s or task_id.startswith(s + ".") for s in self.selected)


class _BranchStr(_Branch, str):
    pass


class _BranchList(_Branch, list):
    pass


def BranchResult(selected):
    """Wrap a branch callable's return value (a task id, a list of ids, or None for 'follow nothing') in a value that also carries the choice."""
    return _BranchStr(selected) if isinstance(selected, str) else _BranchList([] if selected is None else selected)


import enum


class WeekDay(enum.IntEnum):
    """Airflow's WeekDay: Monday is 1 ... Sunday is 7."""
    MONDAY = 1
    TUESDAY = 2
    WEDNESDAY = 3
    THURSDAY = 4
    FRIDAY = 5
    SATURDAY = 6
    SUNDAY = 7

    @classmethod
    def get_weekday_number(cls, date_time):
        return date_time.isoweekday()


class AirflowException(Exception):
    """Stands in for Airflow's exception so converted callables that raise it need no Airflow import."""


class AirflowTaskTimeout(AirflowException):
    """Raised in a task that ran past its `execution_timeout` (Airflow's exception of the same name): the attempt fails and the retry policy applies."""


class AirflowSkipException(AirflowException):
    """Raised by a task to skip itself: in the graph form the step becomes a skipped step."""


class AirflowFailException(AirflowException, dg.Failure):
    """Raised by a task to fail without retrying (Airflow: `handle_failure(force_fail=True)`). It is a dg.Failure with allow_retries=False, so Dagster's RetryPolicy (asset form, ops, mapped and branch
    steps alike) lets it fail at once, whichever code raised it."""
    def __init__(self, *args):
        dg.Failure.__init__(self, description=(str(args[0]) if args else None), allow_retries=False)
        self.args = args


class AirflowSensorTimeout(AirflowFailException):
    """A sensor ran out its timeout: Airflow force-fails the task (no retry), as for AirflowFailException."""


def af_no_retry(e):
    """True when a failure must not be retried: Airflow's AirflowFailException and AirflowSensorTimeout (force_fail, both dg.Failure with allow_retries=False here) and a plain dg.Failure raised with
    allow_retries=False (the graph form decides retries itself, so it reads this)."""
    return isinstance(e, AirflowFailException) or (isinstance(e, dg.Failure) and not e.allow_retries)


class AirflowNotFoundException(AirflowException):
    """Raised for a connection (or variable) that is not defined, as Airflow does."""


class BashOperator:
    """A BashOperator built and executed inside a task callable (`BashOperator(task_id=..., bash_command=...).execute(context)`): runs the command with `bash -c` as the operator does.
    Called directly the command is NOT rendered as a template (Airflow renders only when the scheduler runs the task), so none is here. A non-zero exit raises AirflowException
    (an exit code in `skip_on_exit_code` raises AirflowSkipException); the return value is the last stdout line."""

    def __init__(self, *, bash_command, task_id=None, env=None, append_env=False, output_encoding="utf-8", skip_on_exit_code=99, cwd=None, **kwargs):
        self.task_id, self.bash_command, self.env, self.append_env, self.cwd = task_id, bash_command, env, append_env, cwd
        self.skip_on_exit_code = skip_on_exit_code
        self.output_encoding = output_encoding

    def execute(self, context=None):
        full_env = {**os.environ, **{k: str(v) for k, v in self.env.items()}} if self.env and self.append_env else ({k: str(v) for k, v in self.env.items()} if self.env else dict(os.environ))
        logging.getLogger(__name__).info("$ %s", self.bash_command)
        proc = subprocess.run(["bash", "-c", self.bash_command], capture_output=True, env=full_env, cwd=self.cwd)
        out = proc.stdout.decode(self.output_encoding, "replace")
        skip = [self.skip_on_exit_code] if isinstance(self.skip_on_exit_code, int) else list(self.skip_on_exit_code or [])
        if proc.returncode in skip:
            raise AirflowSkipException(f"Bash command returned exit code {proc.returncode}. Skipping.")
        if proc.returncode != 0:
            raise AirflowException(f"Bash command failed. The command returned a non-zero exit code {proc.returncode}.")
        lines = out.splitlines()
        return lines[-1].rstrip() if lines else None


def _conn_env_name(conn_id):
    return "AIRFLOW_CONN_" + str(conn_id).upper()


class Connection:
    """Airflow connections from the environment (AIRFLOW_CONN_<CONN_ID>, a URI or Airflow's JSON form), which is what Airflow's own environment backend reads.
    Loud when the variable is missing: nothing is guessed. Dagster's native form is a ConfigurableResource or EnvVar; this keeps `Connection.get(...)` and
    `BaseHook.get_connection(...)` calls working unchanged while you move the secrets there."""

    conn_id = _AfColumn()
    conn_type = _AfColumn()

    def __init__(self, conn_id=None, conn_type=None, host=None, login=None, password=None, schema=None, port=None, extra=None, uri=None, description=None):
        self.conn_id, self.conn_type, self.host, self.login, self.password, self.schema, self.port = conn_id, conn_type, host, login, password, schema, port
        self.description = description
        self.extra = json.dumps(extra) if isinstance(extra, dict) else extra
        if uri:
            self._from_uri(uri)

    def _from_uri(self, uri):
        from urllib.parse import unquote, urlsplit, parse_qsl
        parts = urlsplit(uri if "://" in uri else "//" + uri)
        self.conn_type = (parts.scheme or "").replace("-", "_") or self.conn_type
        if self.conn_type == "postgresql":
            self.conn_type = "postgres"
        self.host = unquote(parts.hostname) if parts.hostname else ""        # Airflow gives "" (not None) for a URI with no host, e.g. sqlite:///path
        self.login = unquote(parts.username) if parts.username else None
        self.password = unquote(parts.password) if parts.password else None
        self.port = parts.port
        self.schema = unquote(parts.path[1:]) if parts.path else None
        if parts.query:
            q = dict(parse_qsl(parts.query, keep_blank_values=True))
            self.extra = q["__extra__"] if list(q) == ["__extra__"] else json.dumps(q)

    @classmethod
    def from_json(cls, value, conn_id=None):
        d = json.loads(value)
        d.pop("conn_id", None)
        if "conn_type" not in d:
            raise AirflowException(f"The connection JSON for {conn_id} has no conn_type")
        return cls(conn_id=conn_id, **d)

    @classmethod
    def get(cls, conn_id):
        raw = _secrets_backend_value("get_conn_value", conn_id)
        if raw is None:
            raw = os.environ.get(_conn_env_name(conn_id))
        if raw is None:
            raise AirflowNotFoundException(
                f"The conn_id `{conn_id}` isn't defined: set the environment variable {_conn_env_name(conn_id)} (a URI or JSON, as Airflow's environment backend reads it), "
                "or move the call to a Dagster ConfigurableResource")
        return cls.from_json(raw, conn_id) if raw.lstrip().startswith("{") else cls(conn_id=conn_id, uri=raw)

    get_connection_from_secrets = get

    @property
    def extra_dejson(self):
        return json.loads(self.extra) if self.extra else {}

    def get_uri(self):
        from urllib.parse import quote
        auth = (quote(self.login or "", safe="") + (":" + quote(self.password or "", safe="") if self.password else "") + "@") if self.login else ""
        host = (self.host or "") + (f":{self.port}" if self.port else "")
        return f"{(self.conn_type or '').replace('_', '-')}://{auth}{host}" + (f"/{self.schema}" if self.schema else "") + (f"?__extra__={quote(self.extra, safe='')}" if self.extra else "")

    def __repr__(self):
        return f"Connection(conn_id={self.conn_id!r}, conn_type={self.conn_type!r}, host={self.host!r})"        # never prints the password


_SM_CLIENT_KEYS = ("region_name", "profile_name", "endpoint_url", "verify", "use_ssl", "aws_access_key_id", "aws_secret_access_key", "aws_session_token")


class SecretsManagerBackend:
    """Airflow's amazon `SecretsManagerBackend` on dagster-aws: `client` is the boto3 Secrets Manager client of `dagster_aws.secretsmanager.SecretsManagerResource`, and `get_variable` / `get_conn_value` /
    `get_config` / `get_connection` build the secret's path (`<prefix><sep><id>`) and read it through that client, with the provider's own rules (the lookup pattern, a missing or invalid secret is None, a JSON
    connection secret gets its keys standardised). Client settings the resource has no field for (`role_arn`, `config_kwargs`, `api_version`, ...) raise instead of being dropped."""

    def __init__(self, connections_prefix="airflow/connections", connections_lookup_pattern=None, variables_prefix="airflow/variables", variables_lookup_pattern=None,
                 config_prefix="airflow/config", config_lookup_pattern=None, sep="/", extra_conn_words=None, **kwargs):
        self.connections_prefix = connections_prefix.rstrip(sep) if connections_prefix else connections_prefix
        self.variables_prefix = variables_prefix.rstrip(sep) if variables_prefix else variables_prefix
        self.config_prefix = config_prefix.rstrip(sep) if config_prefix else config_prefix
        self.connections_lookup_pattern, self.variables_lookup_pattern, self.config_lookup_pattern = connections_lookup_pattern, variables_lookup_pattern, config_lookup_pattern
        self.sep = sep
        self.are_secret_values_urlencoded = False
        self.extra_conn_words = extra_conn_words or {}
        self.profile_name = kwargs.get("profile_name", None)
        self.api_version = kwargs.pop("api_version", None)
        self.use_ssl = kwargs.pop("use_ssl", None)
        self.kwargs = kwargs
        self._client = None

    @staticmethod
    def build_path(path_prefix, secret_id, sep="/"):
        return f"{path_prefix}{sep}{secret_id}"

    @property
    def client(self):
        if self._client is None:
            if self.api_version is not None:
                raise NotImplementedError("SecretsManagerBackend(api_version=...) has no counterpart on dagster-aws's SecretsManagerResource")
            extra = {k: v for k, v in self.kwargs.items() if v is not None}
            bad = sorted(set(extra) - set(_SM_CLIENT_KEYS))
            if bad:
                raise NotImplementedError(f"SecretsManagerBackend client settings {bad} are not mirrored (supported: {list(_SM_CLIENT_KEYS)})")
            from dagster_aws.secretsmanager import SecretsManagerResource
            if self.use_ssl is not None:
                extra["use_ssl"] = self.use_ssl
            self._client = SecretsManagerResource(**extra).get_client()
        return self._client

    def _standardize_secret_keys(self, secret):
        words = {"login": ["login", "user", "username", "user_name"], "password": ["password", "pass", "key"], "host": ["host", "remote_host", "server"], "port": ["port"],
                 "schema": ["database", "schema"], "conn_type": ["conn_type", "conn_id", "connection_type", "engine"], "extra": ["extra"]}
        for field, more in self.extra_conn_words.items():
            words["login" if field == "user" else field].extend(more)
        return {field: next((v for k, v in secret.items() if k in ws), None) for field, ws in words.items()}

    def _get_secret(self, path_prefix, secret_id, lookup_pattern):
        import re as _re
        if lookup_pattern and not _re.match(lookup_pattern, secret_id, _re.IGNORECASE):
            return None
        path = self.build_path(path_prefix, secret_id, self.sep) if path_prefix else secret_id
        try:
            return self.client.get_secret_value(SecretId=path).get("SecretString")
        except self.client.exceptions.ResourceNotFoundException:
            return None
        except self.client.exceptions.InvalidParameterException:
            return None

    def get_conn_value(self, conn_id):
        if self.connections_prefix is None:
            return None
        secret = self._get_secret(self.connections_prefix, conn_id, self.connections_lookup_pattern)
        if secret is not None and secret.strip().startswith("{"):
            return json.dumps(self._standardize_secret_keys(json.loads(secret)))
        return secret

    get_conn_uri = get_conn_value

    def get_variable(self, key):
        return None if self.variables_prefix is None else self._get_secret(self.variables_prefix, key, self.variables_lookup_pattern)

    def get_config(self, key):
        return None if self.config_prefix is None else self._get_secret(self.config_prefix, key, self.config_lookup_pattern)

    def get_connection(self, conn_id):
        value = self.get_conn_value(conn_id)
        if not value:
            return None
        return Connection.from_json(value, conn_id) if value.startswith("{") else Connection(conn_id=conn_id, uri=value)


_AF_SECRETS = {}


def _secrets_backend_value(method, key):
    """The value Airflow's configured secrets backend serves for a Variable or Connection, or None. Honoured: AIRFLOW__SECRETS__BACKEND naming the amazon SecretsManagerBackend, with its
    AIRFLOW__SECRETS__BACKEND_KWARGS (JSON); no other backend is mirrored (it is ignored, as before), and a backend set in airflow.cfg is not read."""
    spec = os.environ.get("AIRFLOW__SECRETS__BACKEND") or ""
    if not spec.endswith("SecretsManagerBackend"):
        return None
    raw = os.environ.get("AIRFLOW__SECRETS__BACKEND_KWARGS") or "{}"
    if _AF_SECRETS.get("key") != (spec, raw):
        _AF_SECRETS.update(key=(spec, raw), backend=SecretsManagerBackend(**json.loads(raw)))
    return getattr(_AF_SECRETS["backend"], method)(key)


class _ConnNamespace:
    """`context["conn"].my_conn_id` / `conn.get("my_conn_id")`: the Connection from the environment (loud when its variable is not set)."""

    def __getattr__(self, conn_id):
        if conn_id.startswith("__"):
            raise AttributeError(conn_id)
        return Connection.get(conn_id)

    def get(self, conn_id, default_conn=None):
        try:
            return Connection.get(conn_id)
        except AirflowNotFoundException:
            return default_conn


class BaseHook:
    """`BaseHook.get_connection(conn_id)` from the environment (see Connection). A provider hook subclass is not mirrored: its methods raise instead of guessing."""

    @classmethod
    def get_connection(cls, conn_id):
        return Connection.get(conn_id)


class _AfNotMirrored(NotImplementedError, AttributeError):
    """Raised for a session / settings call the runtime does not serve. It is also an AttributeError, so `getattr(obj, "name", None)` over a module's star-imported names (a reconstructor scanning for jobs) is a plain miss."""


_SESSION_MODELS = {}


class _AfQuery:
    """`session.query(Variable)` / `session.query(Connection)` on the environment: the rows are what Variable.get / Connection.get return. Supported: filter / filter_by with `==` and `in_` on the key
    column (and `==` on the others), first, one, one_or_none, all, count. A query with no key criterion (it would have to list the whole table) and every other method raises NotImplementedError."""

    def __init__(self, model):
        self.model, self.criteria = model, []

    def filter(self, *criteria):
        self.criteria += list(criteria)
        return self

    def filter_by(self, **kw):
        self.criteria += [_AfCrit(k, "eq", v) for k, v in kw.items()]
        return self

    def _rows(self):
        key = "key" if self.model is Variable else "conn_id"
        ids, rest = None, []
        for c in self.criteria:
            if not isinstance(c, _AfCrit):
                raise NotImplementedError(f"session.query({self.model.__name__}).filter(...) takes `Model.column == value` or `.in_([...])` only (got {c!r})")
            if c.col == key:
                these = [c.val] if c.op == "eq" else c.val
                ids = these if ids is None else [i for i in ids if i in these]
            else:
                rest.append(c)
        if ids is None:
            raise NotImplementedError(f"session.query({self.model.__name__}) without a {key} criterion would list every {self.model.__name__} of the Airflow metadata database: there is no table here, "
                                      f"only the environment (AIRFLOW_{'VAR' if self.model is Variable else 'CONN'}_<ID>); name the {key} values the code needs")
        rows = []
        for i in ids:
            if self.model is Variable:
                v = Variable.get(i, default_var=None)
                row = None if v is None else Variable(key=i, val=v if isinstance(v, str) else json.dumps(v))
            else:
                try:
                    row = Connection.get(i)
                except AirflowNotFoundException:
                    row = None
            if row is not None and all((getattr(row, c.col, None) == c.val) if c.op == "eq" else (getattr(row, c.col, None) in c.val) for c in rest):
                rows.append(row)
        return rows

    def all(self):
        return self._rows()

    def first(self):
        rows = self._rows()
        return rows[0] if rows else None

    def one_or_none(self):
        rows = self._rows()
        if len(rows) > 1:
            raise RuntimeError("Multiple rows were found when one or none was required")
        return rows[0] if rows else None

    def one(self):
        rows = self._rows()
        if len(rows) != 1:
            raise RuntimeError(f"Expected one row, found {len(rows)}")
        return rows[0]

    def count(self):
        return len(self._rows())

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise _AfNotMirrored(f"session.query({self.model.__name__}).{name}(...) is not mirrored: the runtime reads Variables and Connections from the environment, there is no metadata database session")


class _AfSession:
    """The stand-in for the SQLAlchemy session `provide_session` / `create_session` / `settings.Session()` hand out. Only `query(Variable | Connection)` reads (through the environment, see _AfQuery);
    commit, rollback, flush, close and expunge_all do nothing (nothing was written); every other call raises NotImplementedError naming it: Dagster's storage is not an Airflow metadata database."""

    def query(self, *models):
        if len(models) != 1 or models[0] not in (Variable, Connection):
            raise NotImplementedError(f"session.query({', '.join(getattr(m, '__name__', str(m)) for m in models)}): only Variable and Connection are mirrored (from the environment); "
                                      "a DagRun / TaskInstance / XCom query has a Dagster equivalent through context.instance (a DagsterInstance), not a session")
        return _AfQuery(models[0])

    def commit(self):
        return None

    rollback = flush = close = expunge_all = commit

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise _AfNotMirrored(f"session.{name}(...) is not mirrored: there is no Airflow metadata database here (only session.query(Variable | Connection) reads, from the environment)")


class _AfScopedSession(_AfSession):
    """`settings.Session`: calling it gives a session, as Airflow's scoped_session does."""

    def __call__(self):
        return _AfSession()


NEW_SESSION = None
Session = _AfScopedSession()


class _AfSettings:
    """`from airflow import settings`: only `settings.Session` is mirrored."""
    Session = Session

    def __getattr__(self, name):
        if name.startswith("_"):                  # introspection (`inspect.getmembers` over the module, a component loader scan) asks for dunder and private names: they are plain misses
            raise AttributeError(name)
        raise _AfNotMirrored(f"airflow.settings.{name} is not mirrored (only settings.Session is, as a stand-in session over the environment's Variables and Connections)")


settings = _AfSettings()


def provide_session(func):
    """`airflow.utils.session.provide_session`: the function gets a stand-in session (see _AfSession) when its caller passes none."""
    import functools as _ft
    sig = inspect.signature(func)

    @_ft.wraps(func)
    def wrapper(*args, **kwargs):
        if "session" in sig.bind_partial(*args, **kwargs).arguments and sig.bind_partial(*args, **kwargs).arguments["session"] is not None:
            return func(*args, **kwargs)
        return func(*args, **{**kwargs, "session": _AfSession()})
    return wrapper


def create_session():
    """`airflow.utils.session.create_session`: a context manager yielding the stand-in session."""
    import contextlib as _cl
    return _cl.nullcontext(_AfSession())


class SqliteHook(BaseHook):
    """Compatibility shim for the commonly used part of Airflow's SqliteHook, on Python's own `sqlite3`: the database file comes from the connection (`AIRFLOW_CONN_<ID>=sqlite:///path/to.db`). Methods:
    get_conn, get_records, get_first, run, insert_rows, get_pandas_df, get_uri. Errors are sqlite3's own, as in Airflow."""

    conn_name_attr = "sqlite_conn_id"
    default_conn_name = "sqlite_default"

    def __init__(self, sqlite_conn_id="sqlite_default", **kwargs):
        self.sqlite_conn_id = sqlite_conn_id

    def get_uri(self):
        var = "AIRFLOW_CONN_" + "".join(c if c.isalnum() or c == "_" else "_" for c in self.sqlite_conn_id).upper()
        uri = os.environ.get(var)
        if not uri:
            raise AirflowNotFoundException(f"The conn_id `{self.sqlite_conn_id}` isn't defined (set {var}=sqlite:///path/to.db)")
        return uri

    def _path(self):
        rest = self.get_uri().split("sqlite://", 1)[-1].split("?", 1)[0]
        return "/" + rest.lstrip("/") if rest.startswith("//") else rest or ":memory:"

    def get_conn(self):
        import sqlite3
        return sqlite3.connect(self._path())

    def get_records(self, sql, parameters=None):
        with self.get_conn() as conn:
            cur = conn.execute(sql, parameters or ())
            return cur.fetchall()

    def get_first(self, sql, parameters=None):
        with self.get_conn() as conn:
            return conn.execute(sql, parameters or ()).fetchone()

    def run(self, sql, autocommit=False, parameters=None, handler=None, split_statements=False, return_last=True):
        conn = self.get_conn()
        try:
            last = None
            for stmt in ([sql] if isinstance(sql, str) else list(sql)):
                cur = conn.execute(stmt, parameters or ())
                if handler is not None:
                    last = handler(cur)
            conn.commit()
            return last
        finally:
            conn.close()

    def insert_rows(self, table, rows, target_fields=None, commit_every=1000, replace=False, **kwargs):
        rows = [tuple(r) for r in rows]
        if not rows:
            return
        cols = f" ({', '.join(target_fields)})" if target_fields else ""
        stmt = f"{'REPLACE' if replace else 'INSERT'} INTO {table}{cols} VALUES ({','.join('?' * len(rows[0]))})"
        with self.get_conn() as conn:
            conn.executemany(stmt, rows)

    def get_pandas_df(self, sql, parameters=None, **kwargs):
        import pandas as pd
        with self.get_conn() as conn:
            return pd.read_sql(sql, conn, params=parameters, **kwargs)


class _FilePath(type(__import__("pathlib").Path())):
    """A local ObjectStoragePath. Airflow 2's (universal_pathlib 0.2) `rename` / `replace` read a RELATIVE target as a sibling (relative to the parent directory); Airflow 3's read it against the working directory, like pathlib."""

    @property
    def fs(self):                                            # ObjectStoragePath.fs: the fsspec filesystem (`conn.register_filesystem(path.fs)` in duckdb code)
        try:
            import fsspec
        except ImportError as e:
            raise ImportError("`.fs` on a local ObjectStoragePath needs `pip install fsspec`") from e
        return fsspec.filesystem("file")

    @property
    def protocol(self):
        return "file"

    @property
    def key(self):
        return os.path.abspath(str(self)).lstrip("/")

    def rename(self, target):
        if AF_RT_MAJOR < 3 and isinstance(target, (str, os.PathLike)) and not os.path.isabs(target):
            target = self.parent / os.path.normpath(target)
        return super().rename(target)

    def replace(self, target):
        if AF_RT_MAJOR < 3 and isinstance(target, (str, os.PathLike)) and not os.path.isabs(target):
            target = self.parent / os.path.normpath(target)
        return super().replace(target)


def ObjectStoragePath(path, conn_id=None, **storage_options):
    """Airflow's ObjectStoragePath as plain Python: pathlib.Path for file:// and bare paths; universal_pathlib's UPath for other schemes (pip install universal-pathlib plus
    the fsspec backend, e.g. s3fs). A `conn_id@bucket` netloc or conn_id= reads AIRFLOW_CONN_<ID> (key, secret, endpoint) and fails loudly if it is not set; with no
    connection the backend's default credentials apply, as in Airflow."""
    import pathlib
    from urllib.parse import urlsplit
    text = path.uri if isinstance(path, Asset) else str(path)         # Airflow 2.9+: an ObjectStoragePath built from a Dataset / Asset uses its URI
    parts = urlsplit(text)
    if not parts.scheme or parts.scheme == "file":
        # `file://include/bears` is the RELATIVE path include/bears (fsspec's local filesystem reads the host part as the first segment), resolved against the task's working directory
        return _FilePath(parts.netloc + parts.path if parts.scheme else text)
    netloc = parts.netloc
    if "@" in netloc:
        conn_id, netloc = netloc.rsplit("@", 1)
    uri = f"{parts.scheme}://{netloc}{parts.path}"
    if conn_id:
        c = Connection.get(conn_id)
        if parts.scheme in ("s3", "s3a"):
            if c.login:
                storage_options.setdefault("key", c.login)
            if c.password:
                storage_options.setdefault("secret", c.password)
            ep = c.extra_dejson.get("endpoint_url") or c.extra_dejson.get("host")
            if ep:
                storage_options.setdefault("endpoint_url", ep)
        elif c.login:
            storage_options.setdefault("username", c.login)
            if c.password:
                storage_options.setdefault("password", c.password)
    try:
        from upath import UPath
    except ImportError as e:
        raise ImportError("ObjectStoragePath for " + parts.scheme + ":// needs `pip install universal-pathlib` and the fsspec backend for the scheme (s3fs, gcsfs, adlfs)") from e
    return UPath(uri, **storage_options)


class _LazyPath:
    """A path object built on first use (`af_lazy_path`): every attribute, operator and conversion goes to the real ObjectStoragePath."""

    def __init__(self, args, kwargs):
        object.__setattr__(self, "_args", (args, kwargs))
        object.__setattr__(self, "_real", None)

    def _get(self):
        if self._real is None:
            a, k = self._args
            object.__setattr__(self, "_real", ObjectStoragePath(*a, **k))
        return self._real

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __truediv__(self, other):
        return self._get() / other

    def __rtruediv__(self, other):
        return other / self._get()

    def __fspath__(self):
        return os.fspath(self._get())

    def __str__(self):
        return str(self._get())

    def __repr__(self):
        return repr(self._get())

    def __eq__(self, other):
        return self._get() == (other._get() if isinstance(other, _LazyPath) else other)

    def __hash__(self):
        return hash(self._get())


def af_lazy_path(path, conn_id=None, **storage_options):
    return _LazyPath((path,), {"conn_id": conn_id, **storage_options})


class PokeReturnValue:
    """What a sensor callable may return: done or not, and a value to pass on."""

    def __init__(self, is_done, xcom_value=None):
        self.is_done, self.xcom_value = is_done, xcom_value

    def __bool__(self):
        return bool(self.is_done)


def _skip(context, hard):
    context.add_output_metadata({"airflow/state": "skipped"})
    return Skipped(hard)


af_skip = _skip


def _state(x):
    """An upstream value as an Airflow task state."""
    if isinstance(x, Skipped):
        return "skipped"
    if isinstance(x, Failed) or (isinstance(x, list) and any(isinstance(i, Failed) for i in x)):
        return "failed"
    if isinstance(x, UpstreamFailed) or (isinstance(x, list) and any(isinstance(i, UpstreamFailed) for i in x)):
        return "upstream_failed"
    if isinstance(x, PartialSkip):                                              # a mapped task with a skipped instance counts as skipped for its downstream's trigger rule
        return "skipped"
    return "success"


def _upstream_failed(context):
    context.add_output_metadata({"airflow/state": "upstream_failed"})
    return UpstreamFailed()


def af_gate(context, rule, inputs, task_id, setup=None, sc=None):
    """Airflow's decision for one task from its upstream states (TriggerRuleDep): None to run it, or a marker (Skipped, UpstreamFailed)."""
    if any(isinstance(x, Skipped) and x.hard for x in inputs):
        return _skip(context, True)
    for i, x in enumerate(inputs):
        if isinstance(x, _Branch) and not x.selects(task_id):
            return _skip(context, False)
        if sc and sc[i] is not None and not isinstance(x, (Skipped, Failed, UpstreamFailed)) and not x:
            return _skip(context, sc[i])      # a ShortCircuit that returned a falsy value; its value stays the plain bool Airflow records
    states = [_state(x) for x in inputs]
    n = len(states)
    if not n:
        return None
    ok, sk = states.count("success"), states.count("skipped")
    bad = states.count("failed") + states.count("upstream_failed")
    SKIP, UPF = "skip", "upf"
    if rule == "all_success":
        out = UPF if bad else (SKIP if sk else None)
    elif rule == "all_failed":
        out = SKIP if (ok or sk) else None
    elif rule == "one_success":
        out = SKIP if sk == n else (UPF if ok <= 0 else None)
    elif rule == "one_failed":
        out = None if bad else SKIP
    elif rule == "one_done":
        out = None if (states.count("failed") or ok) else SKIP
    elif rule == "none_failed":
        out = UPF if bad else None
    elif rule == "none_failed_min_one_success":
        out = UPF if bad else (SKIP if sk == n else (UPF if ok == 0 else None))
    elif rule == "none_skipped":
        out = SKIP if sk else None
    elif rule == "all_skipped":
        out = SKIP if (ok or bad) else None
    elif rule == "all_done_min_one_success":
        out = SKIP if sk else (UPF if ok == 0 else None)
    elif rule == "all_done_setup_success":                         # a teardown: skip if every setup was skipped, fail if no setup succeeded
        flags = [i for i, f in enumerate(setup or []) if f]
        if flags and sum(states[i] == "skipped" for i in flags) >= len(flags):
            out = SKIP
        elif flags and not any(states[i] == "success" for i in flags):
            out = UPF
        else:
            out = None
    else:                                                          # all_done, always
        out = None
    if out == SKIP:
        return _skip(context, False)
    if out == UPF:
        return _upstream_failed(context)
    return None


def af_guard(context, run, retries, delay):
    """Run a step so that a failure (after its retries) becomes a Failed value that later steps can react to."""
    try:
        return run()
    except dg.RetryRequested:
        raise
    except AirflowSkipException:
        return af_skip(context, False)
    except Exception as e:                                         # noqa: BLE001
        if context.retry_number < retries and not af_no_retry(e):
            raise dg.RetryRequested(max_retries=retries, seconds_to_wait=delay) from e
        context.add_output_metadata({"airflow/state": "failed", "error": str(e)[:1000]})
        return Failed(f"{type(e).__name__}: {str(e)[:300]}")


def af_task_callbacks(context, run, dag_id, task_id, params, retries, cbs, bash=False):
    """Run a task body with Airflow's task callbacks around it (graph ops, and on_skipped_callback in the asset form). `cbs` maps a callback kind to the functions to call:
    on_execute_callback before the body; then by outcome on_success_callback, on_skipped_callback (AirflowSkipException), on_retry_callback (a failure with attempts left) or on_failure_callback (the last attempt,
    or AirflowFailException). Each function gets the rebuilt task context (ti / task_instance with state, try_number, task_id, dag_id, run_id; dag, dag_run, run_id, ds, task, params, and `exception`
    on a failure, retry or skip). A callback that raises is logged and does not change the task's outcome, as in Airflow. The original exception propagates to the guard / retry policy unchanged."""
    def call(kind, state, exc=None):
        fns = cbs.get(kind) or []
        if not fns:
            return
        ctx = af_context(context, dag_id, task_id, params, {})
        ctx["ti"].state = state
        if exc is not None:
            ctx["exception"] = exc
        token = _AF_CTX.set(ctx)
        try:
            for fn in fns:
                try:
                    fn(ctx)
                except Exception as cb_err:                    # noqa: BLE001  Airflow logs a failing callback and carries on
                    context.log.error(f"{kind} {getattr(fn, '__name__', fn)} of {task_id} raised {type(cb_err).__name__}: {cb_err}")
        finally:
            _AF_CTX.reset(token)
    def hooks(kind, *res):
        """pre_execute(context) / post_execute(context, result): an exception fails the task (and reaches the failure or retry callback), as in Airflow."""
        fns = cbs.get(kind) or []
        if not fns:
            return
        ctx = af_context(context, dag_id, task_id, params, {})
        ctx["ti"].state = "running"
        for fn in fns:
            af_hook(ctx, fn, kind, *res)
    try:
        hooks("pre_execute")                                       # Airflow order: pre_execute, on_execute_callback, execute, post_execute, then the outcome callback
        call("on_execute_callback", "running")
        result = run()
        hooks("post_execute", (result if result is not None else "") if bash else result)
    except dg.RetryRequested:
        raise
    except AirflowSkipException as e:
        call("on_skipped_callback", "skipped", e)
        raise
    except Exception as e:                                         # noqa: BLE001
        if context.retry_number < retries and not af_no_retry(e):
            call("on_retry_callback", "up_for_retry", e)
        else:
            call("on_failure_callback", "failed", e)
        raise
    call("on_success_callback", "success")
    return result


def af_sla_check(context, seconds, key):
    """Airflow's task `sla`: the task should finish within `seconds` of the scheduled time (the schedule tick). A miss is recorded as an observation on the asset;
    the task is not stopped. A run without a scheduler tick (a manual launch) is measured from the run's start."""
    import datetime as _d
    try:
        tag = context.run.tags.get("dagster/scheduled_execution_time")
        if tag:
            start = _d.datetime.fromisoformat(tag)
        else:
            stats = context.instance.get_run_stats(context.run_id)
            start = _d.datetime.fromtimestamp(stats.start_time, _d.timezone.utc) if stats.start_time else None
        if start is None:
            return
        late = (_d.datetime.now(_d.timezone.utc) - (start if start.tzinfo else start.replace(tzinfo=_d.timezone.utc))).total_seconds() - seconds
        if late > 0:
            context.log.warning(f"SLA missed: {key} finished {late:.0f}s after its {seconds:.0f}s deadline")
            context.log_event(dg.AssetObservation(asset_key=dg.AssetKey(key.split("/")), metadata={
                "sla_breach": True, "sla_expected_seconds": seconds, "sla_overrun_seconds": late}))
    except Exception as e:                                         # noqa: BLE001  a monitoring failure must not fail the task
        context.log.warning(f"could not evaluate the SLA of {key}: {e}")


def af_s3_mapped(client, op_type, f):
    """A mapped S3 operator: one instance's arguments (the fixed ones merged with its expanded ones)."""
    if op_type == "S3ListOperator":
        return s3_list_keys(client, f.get("bucket"), f.get("prefix"), f.get("delimiter"))
    if op_type == "S3CopyObjectOperator":
        return s3_copy_object(client, f.get("source_bucket_key"), f.get("dest_bucket_key"), f.get("source_bucket_name"), f.get("dest_bucket_name"))
    if op_type == "S3DeleteObjectsOperator":
        if f.get("keys") is None:
            raise dg.Failure(description="S3DeleteObjectsOperator by prefix or date range is not supported in a mapped task")
        return s3_delete_keys(client, f.get("bucket"), f.get("keys"))
    if op_type == "S3CreateObjectOperator":
        return s3_create_object(client, f.get("s3_bucket"), f.get("s3_key"), f.get("data"), bool(f.get("replace")), f.get("encoding"))
    return s3_upload_file(client, f.get("filename"), f.get("dest_bucket"), f.get("dest_key"), bool(f.get("replace")))


def af_snowflake_mapped(context, op_type, conn, overrides, f):
    """A mapped Snowflake operator: COPY INTO with this instance's arguments, or its SQL."""
    ov = {**overrides, **{k: f[k] for k in ("warehouse", "database", "role", "schema") if f.get(k)}}
    if op_type == "CopyFromExternalStageToSnowflakeOperator":
        kw = {k: f.get(k) for k in ("table", "stage", "file_format", "schema", "prefix", "files", "pattern", "copy_options", "validation_mode")}
        return snowflake_run(context, conn, ov, [copy_into_sql(**kw)])
    sql = f.get("sql")
    return snowflake_run(context, conn, ov, [sql] if isinstance(sql, str) else list(sql or []), split=True)


def af_timeout(fn, seconds, label=""):
    """`execution_timeout` on a Python task, enforced in the step. In the main thread a SIGALRM interval timer raises AirflowTaskTimeout in the running code (it interrupts `time.sleep`, blocking
    reads and ordinary Python); in any other thread (SIGALRM works only in the main thread) a watchdog thread raises it asynchronously in the step's thread, which takes effect the next time that
    thread runs Python bytecode (a long C call such as a blocking socket read is not interrupted until it returns). The exception is a failed attempt, so the task's retries apply, as in Airflow."""
    import functools
    import signal
    import threading

    msg = f"Timeout of {seconds} s exceeded (execution_timeout{' of ' + label if label else ''})"

    @functools.wraps(fn)
    def run(*args, **kwargs):
        if hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread():
            def _alarm(signum, frame):
                raise AirflowTaskTimeout(msg)
            old = signal.signal(signal.SIGALRM, _alarm)
            signal.setitimer(signal.ITIMER_REAL, float(seconds))
            try:
                return fn(*args, **kwargs)
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old)
        import ctypes
        tid = threading.get_ident()
        fired = []

        def _fire():
            fired.append(True)
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(AirflowTaskTimeout))
        timer = threading.Timer(float(seconds), _fire)
        timer.daemon = True
        timer.start()
        try:
            return fn(*args, **kwargs)
        except AirflowTaskTimeout as e:
            raise AirflowTaskTimeout(msg) from e if not e.args else e
        finally:
            timer.cancel()
    return run


def af_sync(fn):
    """An async callable run to completion (Airflow's PythonOperator awaits nothing: a coroutine function is run with asyncio)."""
    import asyncio
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


def af_xcom_key(value, key):
    """A named XCom of a task that returns a dict with multiple_outputs: Airflow pushes each dict key as its own XCom."""
    return value.get(key) if isinstance(value, dict) else None


class AfTaskRef:
    """A task defined in the DAG body that a callable names (`astronauts.operator.task_id`, `skip_roster.task_id`): the Airflow task id, group prefix included."""

    def __init__(self, task_id):
        self.task_id = task_id

    @property
    def operator(self):
        return self

    def __repr__(self):
        return f"AfTaskRef({self.task_id!r})"


class LoopDecision:
    """What an `until` callable of a loop returns in Airflow 3.4: whether to stop, and why."""

    def __init__(self, stop, reason=None):
        self.stop, self.reason = bool(stop), reason


def af_loop_ti(task_id, map_index):
    """The `ti` a loop body's task is handed: its id and (for a mapped task) the item's position, as `ti.map_index`."""
    return types.SimpleNamespace(task_id=task_id, map_index=-1 if map_index is None else map_index, try_number=1,
                                 id=_uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, f"airflow-ti/{task_id}/{map_index}"))


class _LoopState:
    def __init__(self, index, max_iterations, previous, result=None):
        self.index, self.max_iterations, self.previous, self.result = index, max_iterations, previous, result


def af_loop(body, until, max_iterations):
    """An Airflow 3.4 task-group loop: run the body (the group's tasks, in order) up to max_iterations times. `loop.index` starts at 1 and `loop.previous` is the
    preceding iteration's result (None on the first). After each iteration `until(loop=...)` decides: a LoopDecision, a bool, or a (stop, reason) pair. Without an
    `until` the body runs exactly max_iterations times; with one, running out of iterations before it says stop fails the step."""
    previous = None
    result = None
    for index in range(1, max_iterations + 1):
        result = body(_LoopState(index, max_iterations, previous))
        if until is not None:
            decision = until(loop=_LoopState(index, max_iterations, previous, result))
            if isinstance(decision, LoopDecision):
                stop = decision.stop
            elif isinstance(decision, bool):
                stop = decision
            elif isinstance(decision, tuple) and len(decision) == 2 and isinstance(decision[0], bool):
                stop = decision[0]
            else:
                raise dg.Failure(description=f"the loop's until callable must return a LoopDecision, a bool or a (stop, reason) pair, not {decision!r}")
            if stop:
                return result
        previous = result
    if until is not None:
        raise dg.Failure(description=f"the loop ran {max_iterations} iterations and its until callable never said stop")
    return result


def af_map_items(fns, items):
    """`.map(f)` on an XCom: each item through the functions in turn; an item whose function raises AirflowSkipException becomes a Skipped marker: Airflow skips that mapped task instance."""
    out = []
    for x in items:
        try:
            for f in fns:
                x = f(x)
        except AirflowSkipException:
            out.append(Skipped())                        # the mapped instance for this item exists and is skipped (its downstream under all_success is skipped too)
            continue
        out.append(x)
    return out


def structural_size(value):
    """The number of items of a sized result (list, dict, string, DataFrame), or None when it has no size: used by the generated structural asset checks."""
    try:
        if hasattr(value, "shape") and hasattr(value, "columns"):
            return len(value)
        return len(value)
    except TypeError:
        return None


def returned_value_check(asset_key):
    """The structural `returned_value_present` check of one asset, built once here for every asset instead of being written out per asset (the value is loaded by the IO manager)."""
    @dg.asset_check(asset=dg.AssetKey(asset_key), name="returned_value_present", blocking=False,
                    description="Structural check generated from the Airflow DAG (not a business check): the task's return value is consumed downstream, so it must not be None; an empty list, dict, string or DataFrame is a warning.")
    def _returned_value_present(value) -> dg.AssetCheckResult:
        if value is None:
            return dg.AssetCheckResult(passed=False, severity=dg.AssetCheckSeverity.ERROR, metadata={"kind": "structural", "why": "the value is None but a downstream task consumes it"})
        size = structural_size(value)
        if size == 0:
            return dg.AssetCheckResult(passed=False, severity=dg.AssetCheckSeverity.WARN, metadata={"kind": "structural", "size": 0, "why": "the value is empty"})
        return dg.AssetCheckResult(passed=True, metadata={"kind": "structural", "type": type(value).__name__, **({"size": size} if size is not None else {})})
    return _returned_value_present


def af_caveat(reason, skip=False):
    """A task the converter could not translate. It fails with the reason, or (skip mode) returns nothing so the rest of the DAG runs."""
    if skip:
        return None
    raise dg.Failure(description=f"AIRFLOW-CAVEAT: {reason}", allow_retries=False)      # a stub fails the same way every time: no retries (they only delay the failure)


def af_run_if(fn, cond, run=True):
    """@task.run_if / @task.skip_if: the condition gets the task context; the task skips itself when run_if is false (skip_if is true)."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if bool(cond(_AF_CTX.get() or {})) != run:
            raise AirflowSkipException("the run_if / skip_if condition skipped the task")
        return fn(*a, **kw)
    return wrapper


def af_skippable(context, run):
    """Run a step; a raised AirflowSkipException skips the step (and what depends on it under its trigger rule) instead of failing it."""
    try:
        return run()
    except AirflowSkipException:
        return af_skip(context, False)


def af_finish(context, values, ignore=(), leaves=None):
    """The last step of a failure-aware DAG. Airflow decides a DAG run by its LEAF tasks: the run fails if a leaf failed or was upstream-failed,
    so a failed task whose downstream (a cleanup, an alert) succeeded does not fail the run. A failed teardown does not either, unless it asks to."""
    failed = []
    for name, v in values.items():
        if name in ignore or (leaves is not None and name not in leaves):
            continue
        items = v if isinstance(v, list) else [v]
        failed += [f"{name}: {i.error if isinstance(i, Failed) else 'an upstream task failed'}" for i in items if isinstance(i, (Failed, UpstreamFailed))]
    if failed:
        raise dg.Failure(description="tasks failed: " + "; ".join(failed))


af_datetime, af_time = _dt.datetime, _dt.time          # public names: generated modules import the runtime with *


def _target_times_as_dates(base, lower, upper):
    """Airflow's combination of time-of-day bounds with the date being checked."""
    if isinstance(lower, _dt.datetime) and isinstance(upper, _dt.datetime):
        return lower, upper
    if lower is not None and isinstance(lower, _dt.time):
        lower = _dt.datetime.combine(base, lower)
    if upper is not None and isinstance(upper, _dt.time):
        upper = _dt.datetime.combine(base, upper)
    if lower is None or upper is None:
        return lower, upper
    if upper < lower:
        upper += _dt.timedelta(days=1)
    return lower, upper


def _in_tz(dt, tz):
    return None if dt is None else (dt.replace(tzinfo=tz) if dt.tzinfo is None else dt)


def branch_datetime(ctx, lower, upper, if_true, if_false, tzname):
    """BranchDateTimeOperator: follow if_true when the time (the system's, or the logical date) is inside [lower, upper]."""
    import zoneinfo
    tz = zoneinfo.ZoneInfo(tzname)
    now = ctx["logical_date"] if ctx is not None else _dt.datetime.now(_dt.timezone.utc)
    lower, upper = _target_times_as_dates(now, lower, upper)
    lower, upper = _in_tz(lower, tz), _in_tz(upper, tz)
    if upper is not None and upper < now:
        return if_false
    if lower is not None and lower > now:
        return if_false
    return if_true


_WEEKDAYS = {"MONDAY": 1, "TUESDAY": 2, "WEDNESDAY": 3, "THURSDAY": 4, "FRIDAY": 5, "SATURDAY": 6, "SUNDAY": 7}


def branch_weekday(ctx, week_day, if_true, if_false, tzname):
    """BranchDayOfWeekOperator: follow if_true when today (the system's day in the DAG timezone, or the logical date) is one of week_day."""
    import zoneinfo
    days = {d if isinstance(d, int) else _WEEKDAYS[d.upper()] for d in ([week_day] if isinstance(week_day, (str, int)) else week_day)}   # names, or Airflow's WeekDay numbers (Monday=1)
    now = ctx["logical_date"] if ctx is not None else _dt.datetime.now(_dt.timezone.utc).astimezone(zoneinfo.ZoneInfo(tzname))
    return if_true if now.isoweekday() in days else if_false


af_utcnow = lambda: _dt.datetime.now(_dt.timezone.utc)
af_timedelta = _dt.timedelta


def af_poke(context, check, interval, timeout, soft_fail=False):
    """BaseSensorOperator.execute in `poke` mode: check, give up (or skip, with soft_fail) once the timeout has passed, sleep, repeat. A timeout is Airflow's AirflowSensorTimeout:
    the task is force-failed with NO retry (taskinstance.py: `except (AirflowFailException, AirflowSensorTimeout): handle_failure(force_fail=True)`), so the failure is not retryable here either."""
    import time
    start = time.monotonic()
    while True:
        result = check()
        if getattr(result, "is_done", result):
            return getattr(result, "xcom_value", None)
        if time.monotonic() - start > timeout:
            if soft_fail:
                return af_skip(context, False)
            raise dg.Failure(description=f"Sensor has timed out after {timeout} s", allow_retries=False)
        time.sleep(interval)


def bash_sensor(command, env, retry_exit_code):
    """BashSensor.poke: true on exit 0; with retry_exit_code, that code means try again and any other non-zero code fails."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="airflowtmp") as tmp:
        proc = subprocess.run(["bash", "-c", command], cwd=tmp, env=env, capture_output=True, text=True)
    if proc.returncode == 0:
        return True
    if retry_exit_code is not None:
        if proc.returncode == retry_exit_code:
            return False
        raise dg.Failure(description=f"Command exited with return code {proc.returncode}", allow_retries=False)      # BashSensor raises AirflowFailException here: no retry
    return False


def file_sensor(filepath, recursive, fs_conn_id="fs_default"):
    """FileSensor.poke: a file matching the glob, or a directory that holds files, under the connection's base path (`extra` `path`, as Airflow's FSHook reads it). The default `fs_default`
    needs no variable (base path /); any other connection is read from AIRFLOW_CONN_<ID> and is loud when it is missing."""
    import glob
    import os
    if fs_conn_id == "fs_default" and _conn_env_name(fs_conn_id) not in os.environ:
        base = "/"
    else:
        base = Connection.get(fs_conn_id).extra_dejson.get("path", "")
    for path in glob.glob(os.path.join(base, filepath), recursive=recursive):
        if os.path.isfile(path):
            return True
        for _, _, files in os.walk(path):
            if files:
                return True
    return False


def time_sensor_target(time_str, tzname):
    """TimeSensor: today's date in the DAG timezone at the given time, as a UTC moment."""
    import zoneinfo
    tz = zoneinfo.ZoneInfo(tzname)
    return _dt.datetime.combine(_dt.datetime.now(tz), _dt.time.fromisoformat(time_str), tz).astimezone(_dt.timezone.utc)


def reconstruct_dag_job(module, job_name):
    """Rebuild a converted DAG's job in a fresh process, for execute_job (the same mechanism as the registry's trigger_job_asset)."""
    import importlib
    mod = importlib.import_module(module)
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    return dg.Definitions(assets=assets, jobs=[v for v in vars(mod).values() if getattr(v, "name", None) == job_name and hasattr(v, "selection")]).get_job_def(job_name)


def trigger_dag_run(context, calling_module, dag_id, conf=None, wait=True):
    """TriggerDagRunOperator: launch the other converted DAG's job here. With wait, fail if its run fails; without, start the run in a
    background thread and move on (the registry's trigger_job_asset `wait: false` does the same)."""
    from dagster._core.definitions.reconstruct import build_reconstructable_job
    name = "".join(c if c.isalnum() or c == "_" else "_" for c in dag_id)
    name = f"_{name}" if name[:1].isdigit() else name           # the module and the job of a converted DAG are named like this
    module = calling_module.rsplit(".", 1)[0] + "." + name
    job = build_reconstructable_job(__name__, "reconstruct_dag_job", reconstructable_kwargs={"module": module, "job_name": name})
    tags = {"airflow/triggered_by": context.run.run_id, **({"airflow/conf": json.dumps(conf)} if conf else {})}
    cfg = {"execution": {"config": {"in_process": {}}}} if context.instance.is_ephemeral else None       # an ephemeral instance cannot coordinate subprocesses
    if not wait:
        import threading
        threading.Thread(target=lambda: dg.execute_job(job, instance=context.instance, tags=tags, run_config=cfg, raise_on_error=False), daemon=False).start()
        context.log.info(f"launched {dag_id!r} without waiting")
        return
    result = dg.execute_job(job, instance=context.instance, tags=tags, run_config=cfg)
    if not result.success:
        raise dg.Failure(description=f"the triggered DAG {dag_id!r} failed (run {result.run_id})", metadata={"triggered_run_id": result.run_id})


DATASET_KEYS_MODE = "path"


def asset_key_of(ref):
    """The Dagster asset key of an Airflow asset or dataset name or URI (the converter names assets the same way)."""
    import re as _re
    from urllib.parse import urlparse

    def safe_(p):
        s_ = _re.sub("[^0-9A-Za-z_]", "_", p)
        return f"_{s_}" if s_[:1].isdigit() else s_
    if DATASET_KEYS_MODE == "script-orchestrator":
        cleaned = _re.sub(r"^[a-z]+://", "", ref)
        return [f"airflow_dataset_{_re.sub('_+', '_', _re.sub('[^A-Za-z0-9_]', '_', cleaned)).strip('_')}"]
    u = urlparse(ref)
    parts = [u.scheme, u.netloc, *u.path.strip("/").split("/")] if u.scheme and u.netloc else [ref]
    return [safe_(p) for p in parts if p]


class Asset:
    """An Airflow Asset: a name or URI that maps to a Dagster asset key. A plain class with the attributes callables read (`name`, `uri`, `group`, `extra`), so a callable that is handed one
    (or builds one to return) runs; the key mapping for outlets and inlets is separate (`key`)."""

    def __init__(self, name=None, uri=None, *, group="asset", extra=None, **kwargs):
        self.uri = uri if uri is not None else name              # Airflow: one of the two given, the other defaults to it
        self.name = name if name is not None else uri
        self.group, self.extra = group, (extra if extra is not None else {})
        self.ref = uri or name

    @property
    def key(self):
        return asset_key_of(self.ref)

    def __repr__(self):
        return f"Asset(name={self.name!r}, uri={self.uri!r}, group={self.group!r}, extra={self.extra!r})"

    def __eq__(self, other):
        return isinstance(other, Asset) and (self.name, self.uri) == (other.name, other.uri)

    def __hash__(self):
        return hash((self.name, self.uri))


class Dataset(Asset):
    """Airflow 2's `Dataset(uri, extra=None)`: the same plain class (`uri`, `extra`; `name` is the URI)."""

    def __init__(self, uri=None, extra=None, **kwargs):
        super().__init__(name=uri, uri=uri, extra=extra, **kwargs)
        self.extra = extra

    def __repr__(self):
        return f"Dataset(uri={self.uri!r}, extra={self.extra!r})"


class AssetAlias:
    def __init__(self, name):
        self.name, self.ref = name, name


DatasetAlias = AssetAlias


class Metadata:
    """`yield Metadata(asset, {"k": v})` from a task: metadata on that asset's materialization."""

    def __init__(self, asset, extra, alias=None):
        self.asset, self.extra, self.alias = asset, dict(extra or {}), alias


class _OutletEvent:
    def __init__(self):
        self.extra, self.added, self.partitions = {}, [], []

    def add_partitions(self, keys):
        """PartitionedAtRuntime: the partition key(s) of this asset that this run produced."""
        self.partitions += [keys] if isinstance(keys, str) else list(keys)

    def add(self, asset, extra=None):
        self.added.append((asset, dict(extra or {})))


def _meta_value(v):
    try:
        json.dumps(v)
    except TypeError:
        return str(v)
    return dg.MetadataValue.json(v) if isinstance(v, (dict, list)) else v


class _OutletEvents:
    """outlet_events[asset].extra = {...}: becomes metadata on the materialization of that asset."""

    def __init__(self, context):
        self._ctx, self._events = context, {}

    def __getitem__(self, asset):
        return self._events.setdefault(tuple(asset_key_of(getattr(asset, "ref", asset))), _OutletEvent())

    def flush(self):
        try:
            own = self._ctx.asset_key                                  # raises in a multi-asset context
        except Exception:                                              # noqa: BLE001
            own = None
        for key, ev in self._events.items():
            if ev.extra:
                meta = {k: _meta_value(v) for k, v in ev.extra.items()}
                if own is not None and tuple(own.path) == key:
                    self._ctx.add_output_metadata(meta)
                else:
                    self._ctx.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey(list(key)), metadata=meta))
            for pk in dict.fromkeys(ev.partitions):            # duplicate keys collapse to one event, as in Airflow
                af_report_partition(self._ctx, key, pk, {k: _meta_value(v) for k, v in ev.extra.items()})
            for added, extra in ev.added:                      # an alias resolved at run time: the asset it names is materialized
                self._ctx.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey(asset_key_of(added.ref)), metadata={k: _meta_value(v) for k, v in extra.items()}))


def af_report_partition(context, key, partition, metadata=None):
    """Record a partition of a dynamically partitioned asset that a run chose while it ran: register the key, then report the materialization for it."""
    name = "_".join(key)
    if not context.instance.has_dynamic_partition(name, partition):
        context.instance.add_dynamic_partitions(name, [partition])
    context.instance.report_runless_asset_event(dg.AssetMaterialization(asset_key=dg.AssetKey(list(key)), partition=partition, metadata=metadata or None))


def af_runtime_partition_tag(context, key):
    """A run launched for one partition key (the run tag `airflow/partition_key`): that key is recorded for the asset when the step succeeds."""
    tag = context.run.tags.get("airflow/partition_key")
    if tag:
        af_report_partition(context, key, tag)


class _InletEvent:
    def __init__(self, record):
        self.timestamp = record.timestamp
        self.run_id = record.run_id
        mat = record.asset_materialization
        self.extra = {k: getattr(v, "value", v) for k, v in (mat.metadata if mat else {}).items()}


_AF_TRIGGERS = {}


def af_triggers(dag_id, refs):
    """Registered by a converted DAG module that an asset update triggers: {Airflow asset reference: Dagster asset key path}."""
    _AF_TRIGGERS[dag_id] = refs


class _TriggeringEvents(_abc.Mapping):
    """`triggering_asset_events` / `triggering_dataset_events`: {asset reference: [events that triggered this run]}, empty for a run nothing triggered (a manual run), as in Airflow.
    A run Dagster's automation launched (tag dagster/from_automation_condition) gets, for each triggering asset, its materializations since the last earlier run of the same job
    started (all of them when there was none) and before this run was created; each event has `.extra` (the materialization metadata), `.timestamp` and `.run_id` (the Dagster run that
    materialized it; Airflow's `source_dag_run` is not recorded)."""

    def __init__(self, context, dag_id):
        self._ctx, self._dag_id, self._data = context, dag_id, None

    def _load(self):
        if self._data is not None:
            return self._data
        self._data = {}
        refs = _AF_TRIGGERS.get(self._dag_id) or {}
        run = getattr(self._ctx, "run", None)
        if not refs or "dagster/from_automation_condition" not in dict(getattr(run, "tags", None) or {}):
            return self._data
        instance = self._ctx.instance
        upper = lower = None
        try:
            rec = instance.get_run_record_by_id(run.run_id)
            upper = rec.create_timestamp.timestamp()
            earlier = instance.get_run_records(dg.RunsFilter(job_name=run.job_name, created_before=rec.create_timestamp), limit=1)
            lower = earlier[0].create_timestamp.timestamp() if earlier else None
        except Exception:                                    # noqa: BLE001  no run record (a bare context)
            pass
        for ref, key in refs.items():
            records = instance.get_event_records(dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(key)), limit=200, ascending=False)
            events = [_InletEvent(r) for r in reversed(list(records)) if (lower is None or r.timestamp > lower) and (upper is None or r.timestamp <= upper)]
            if events:
                self._data[ref] = events
        return self._data

    def __getitem__(self, ref):
        data = self._load()
        return data.get(getattr(ref, "uri", None) or getattr(ref, "name", None) or ref, [])         # Airflow's accessor is a defaultdict(list): an asset with no event is an empty list

    def __iter__(self):
        return iter(self._load())

    def __len__(self):
        return len(self._load())


class _InletEvents:
    """inlet_events[asset]: the asset's materializations, oldest first, each with the metadata it carried as `.extra`."""

    def __init__(self, context):
        self._ctx = context

    def __getitem__(self, asset):
        records = self._ctx.instance.get_event_records(
            dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(asset_key_of(getattr(asset, "ref", asset)))), limit=200, ascending=False)
        return [_InletEvent(r) for r in reversed(list(records))]

    def for_asset(self, *, name=None, uri=None, alias_name=None):
        return self[uri or name or alias_name]


class BaseOperator:
    """Stands in for Airflow's BaseOperator for a copied operator class: it keeps the arguments, offers `self.log`, and the converted task runs `execute`."""
    template_fields: tuple = ()
    do_xcom_push = True

    def __init__(self, *args, task_id=None, **kwargs):
        import logging
        self.task_id = task_id
        self.log = logging.getLogger(f"airflow.task.{task_id}")
        for k, v in kwargs.items():                      # retries, owner and the like are stored and not used
            setattr(self, k, v)

    def execute(self, context):
        raise NotImplementedError

    def render_template_fields(self, context, jinja_env=None):
        """Render this operator's template fields with the task context, as Airflow does before `execute` (an operator that overrides this to add names to the context calls `super()` with the new context)."""
        self._do_render_template_fields(self, self.template_fields, context, jinja_env)

    def _do_render_template_fields(self, parent, template_fields, context, jinja_env=None, *args, **kwargs):
        for f in ((template_fields,) if isinstance(template_fields, str) else (template_fields or ())):       # `template_fields = ("sql")` is a plain string: Airflow reads it as the one field
            if hasattr(parent, f):
                setattr(parent, f, _render_deep(context, getattr(parent, f)))

    def defer(self, *, trigger, method_name, kwargs=None, timeout=None):
        """A deferrable operator, run to completion in place: the trigger's `run()` (an async generator) is driven until its first event, then `method_name(context, event=<payload>, **kwargs)` runs and its
        result is the task's result. Airflow hands the wait to a triggerer process and frees the worker; here the step simply waits (a trigger that never yields an event never returns)."""
        event = _first_trigger_event(trigger)
        raise _TaskDeferred(getattr(self, method_name)(getattr(self, "_af_ctx", None), event=getattr(event, "payload", event), **(kwargs or {})))

    def _run_start_trigger(self, context):
        """An operator with `start_from_trigger` and no `execute`: Airflow starts the trigger from `start_trigger_args` without a worker, then calls `next_method`."""
        a = self.start_trigger_args
        cls = a.trigger_cls
        if isinstance(cls, str):
            raise RuntimeError(f"start_trigger_args names the trigger class {cls!r} as a string and the converter could not find that class next to the operator: copy the class into the module and pass it")
        event = _first_trigger_event(cls(**(a.trigger_kwargs or {})))
        return getattr(self, a.next_method)(context, event=getattr(event, "payload", event), **(a.next_kwargs or {}))


def fetch_all_handler(cursor):
    """The common-sql provider's handler: every row of the statement, or None when it returns no result set (DDL, DML)."""
    if cursor.description is not None:
        return cursor.fetchall()
    return None


def fetch_one_handler(cursor):
    if cursor.description is not None:
        return cursor.fetchone()
    return None


def default_output_processor(results, descriptions):
    return results


def return_single_query_results(sql, return_last, split_statements):
    if split_statements is not None:
        return isinstance(sql, str) and (return_last or not split_statements)
    return isinstance(sql, str) and return_last


class _SqlHook:
    """What `BaseSQLOperator.get_db_hook()` returns (a DbApiHook's `run`, `get_records`, `get_first`, `get_pandas_df`, `insert_rows`, `get_conn`, `descriptions`) on the registry's `sql_url_resource`
    class (`SQLUrlResource`, dagster-community-components 0.10.210): the connection `<CONN_ID>_URL` (a SQLAlchemy URL, the airflow connection's value is not copied) is the resource's `connection_url`, its
    engine opens the DBAPI connection, and the helper methods are the resource's own. `run` is the resource's own `run(handler=...)` (0.10.210: the handler gets the raw DBAPI cursor after each statement, so tuples from `fetch_all_handler`, DDL gives None, one commit at the end; a
    wrapper keeps `descriptions`), except `autocommit=True` with several statements, which commits after each statement like DbApiHook and so still runs on the resource's DBAPI connection here. `conn_type` is the URL's dialect (`mysql`, `postgresql`, `sqlite`, ...: any SQLAlchemy dialect whose driver is installed)."""
    log_sql = True

    def __init__(self, conn_id, hook_params=None, database=None):
        self.conn_id, self.hook_params, self.database = conn_id, dict(hook_params or {}), database
        self.descriptions = []
        self._resource = None
        import logging
        self.log = logging.getLogger("airflow.task")

    @property
    def resource(self):
        if self._resource is None:
            try:
                from dagster_community_components.resources.sql_url_resource.component import SQLUrlResource
            except ImportError as e:
                raise AirflowException("the SQL operators need the registry's sql_url_resource: pip install 'dagster-community-components>=0.10.210' (and the driver of the connection's dialect)") from e
            url = _sql_url(self.conn_id)                     # the same precedence and agreement check as the converted SQL steps: <ID>_URL and AIRFLOW_CONN_<ID> must agree, either alone is enough
            if self.database:
                from sqlalchemy.engine import make_url
                url = make_url(url).set(database=self.database).render_as_string(hide_password=False)
            self._resource = SQLUrlResource(connection_url=url)
        return self._resource

    @property
    def conn_type(self):
        from sqlalchemy.engine import make_url
        return make_url(self.resource.connection_url).get_backend_name()

    def get_conn(self):
        return self.resource.get_engine().raw_connection()

    def get_records(self, sql, parameters=None):
        return self.resource.get_records(sql, parameters)

    def get_first(self, sql, parameters=None):
        return self.resource.get_first(sql, parameters)

    def get_pandas_df(self, sql, parameters=None, **kwargs):
        return self.resource.get_pandas_df(sql, parameters)

    def insert_rows(self, table, rows, target_fields=None, commit_every=1000, replace=False, **kwargs):
        return self.resource.insert_rows(table, rows, target_fields=target_fields, replace=replace, commit_every=commit_every)

    def run(self, sql, autocommit=False, parameters=None, handler=None, split_statements=False, return_last=True):
        self.descriptions = []
        if isinstance(sql, str):
            sql_list = _split_sql(sql) if split_statements else ([sql] if sql.strip() else [])
        else:
            sql_list = list(sql)
        if not sql_list:
            raise ValueError("List of SQL statements is empty")
        single = return_single_query_results(sql, return_last, split_statements)
        if autocommit and len(sql_list) > 1:
            return self._run_committing_each(sql_list, parameters, handler, single)
        seen = []

        def take(cur):                                   # the resource calls this with the DBAPI cursor after each statement (0.10.210 `handler=`): keep the description like DbApiHook.run
            seen.append(cur.description)
            return handler(cur) if handler is not None else None
        self.log.info("Running statements: %s, parameters: %s", sql_list, parameters)
        results = self.resource.run(sql_list, parameters=parameters or None, autocommit=True, return_last=False, handler=take)     # one commit at the end, like DbApiHook.run with autocommit False
        if handler is None:
            return None
        if single:
            self.descriptions = [seen[-1]]
            return results[-1]
        self.descriptions = list(seen)
        return results

    def _run_committing_each(self, sql_list, parameters, handler, single):
        """`autocommit=True` with several statements: DbApiHook commits after each one, so an earlier statement stays committed when a later one fails. The resource's `run` commits once at the end,
        so this one case still runs on the resource's own DBAPI connection and cursor here."""
        conn = self.get_conn()
        try:
            cur = conn.cursor()
            try:
                results, last_result, last_description = [], None, None
                for stmt in sql_list:
                    self.log.info("Running statement: %s, parameters: %s", stmt, parameters)
                    cur.execute(stmt, parameters) if parameters else cur.execute(stmt)
                    if handler is not None:
                        result = handler(cur)
                        if single:
                            last_result, last_description = result, cur.description
                        else:
                            results.append(result)
                            self.descriptions.append(cur.description)
                    conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()
        if handler is None:
            return None
        if single:
            self.descriptions = [last_description]
            return last_result
        return results


class BaseSQLOperator(BaseOperator):
    """The common-sql provider's base class for a SQL operator: `conn_id`, `database`, `hook_params`, and `get_db_hook()` (a `_SqlHook`, on the registry's SQLUrlResource, see there)."""
    conn_id_field = "conn_id"
    template_fields = ("conn_id", "database", "hook_params")

    def __init__(self, *, conn_id=None, database=None, hook_params=None, retry_on_failure=True, **kwargs):
        super().__init__(**kwargs)
        self.conn_id, self.database, self.hook_params, self.retry_on_failure = conn_id, database, hook_params or {}, retry_on_failure
        self._af_hook = None

    @classmethod
    def get_hook(cls, conn_id, hook_params=None):
        return _SqlHook(conn_id, hook_params)

    def get_db_hook(self):
        if self._af_hook is None:
            hook = self.get_hook(conn_id=getattr(self, self.conn_id_field), hook_params=self.hook_params)
            hook.database = self.database or None
            self._af_hook = hook
        return self._af_hook

    def _raise_exception(self, exception_string):
        if self.retry_on_failure:
            raise AirflowException(exception_string)
        raise AirflowFailException(exception_string)


class SQLExecuteQueryOperator(BaseSQLOperator):
    """The common-sql provider's SQLExecuteQueryOperator: `execute` runs `sql` through `get_db_hook().run` and returns the processed result (the handler, `output_processor` and `return_last` rules of the provider)."""
    template_fields = ("sql", "parameters", *BaseSQLOperator.template_fields)
    template_ext = (".sql", ".json")

    def __init__(self, *, sql, autocommit=False, parameters=None, handler=fetch_all_handler, output_processor=None, conn_id=None, database=None, split_statements=None,
                 return_last=True, show_return_value_in_logs=False, **kwargs):
        super().__init__(conn_id=conn_id, database=database, **kwargs)
        self.sql, self.autocommit, self.parameters, self.handler = sql, autocommit, parameters, handler
        self._output_processor = output_processor or default_output_processor
        self.split_statements, self.return_last, self.show_return_value_in_logs = split_statements, return_last, show_return_value_in_logs

    def _process_output(self, results, descriptions):
        if self.show_return_value_in_logs:
            self.log.info("Operator output is: %s", results)
        return self._output_processor(results, descriptions)

    def _should_run_output_processing(self):
        return self.do_xcom_push

    def execute(self, context):
        self.log.info("Executing: %s", self.sql)
        hook = self.get_db_hook()
        extra = {} if self.split_statements is None else {"split_statements": self.split_statements}
        output = hook.run(sql=self.sql, autocommit=self.autocommit, parameters=self.parameters, handler=self.handler if self._should_run_output_processing() else None, return_last=self.return_last, **extra)
        if not self._should_run_output_processing():
            return None
        if return_single_query_results(self.sql, self.return_last, self.split_statements):
            return self._process_output([output], hook.descriptions)[-1]
        result = self._process_output(output, hook.descriptions)
        self.log.info("result: %s", result)
        return result


class _TaskDeferred(Exception):
    def __init__(self, result):
        super().__init__("deferred")
        self.result = result


class BaseTrigger:
    """Airflow's BaseTrigger as a plain class: a subclass's `run()` (an async generator that yields TriggerEvent) is driven by `BaseOperator.defer`."""

    def __init__(self, **kwargs):
        import logging
        self.log = logging.getLogger("airflow.triggers." + type(self).__name__)

    def serialize(self):
        raise NotImplementedError


class TriggerEvent:
    def __init__(self, payload):
        self.payload = payload

    def __repr__(self):
        return f"TriggerEvent({self.payload!r})"


class StartTriggerArgs:
    def __init__(self, trigger_cls, trigger_kwargs=None, next_method=None, next_kwargs=None, timeout=None):
        self.trigger_cls, self.trigger_kwargs, self.next_method, self.next_kwargs, self.timeout = trigger_cls, trigger_kwargs, next_method, next_kwargs, timeout


def _first_trigger_event(trigger):
    import asyncio

    async def first():
        async for event in trigger.run():
            return event
        raise RuntimeError("the trigger finished without yielding an event")
    return asyncio.run(first())


def sync_to_async(fn=None, **_):
    """asgiref's `sync_to_async` without the thread pool or the package: an async wrapper that calls the function in place."""
    import functools

    def deco(f):
        @functools.wraps(f)
        async def run(*a, **k):
            return f(*a, **k)
        return run
    return deco(fn) if fn is not None else deco


class _Conf:
    """`airflow.configuration.conf` read from the environment: `conf.get("section", "key", fallback=...)` is `AIRFLOW__SECTION__KEY`, else the fallback."""

    def get(self, section, key, fallback=None, **_):
        return os.environ.get(f"AIRFLOW__{section}__{key}".upper(), fallback)

    def getboolean(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else v.strip().lower() in ("1", "true", "t", "yes", "y")

    def getint(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else int(v)

    def getfloat(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else float(v)


conf = _Conf()


def apply_defaults(fn):
    return fn


Context = dict


def _render_deep(ctx, v):
    if isinstance(v, str):
        return render(ctx, v) if "{{" in v or "{%" in v else v
    if isinstance(v, (list, tuple)):
        return type(v)(_render_deep(ctx, x) for x in v)
    if isinstance(v, dict):
        return {k: _render_deep(ctx, x) for k, x in v.items()}
    return v


def run_operator(op, ctx):
    """Render the operator's template fields (as Airflow does before execute) and run it with the rebuilt task context."""
    op.render_template_fields(ctx)
    op._af_ctx = ctx
    try:
        if type(op).execute is BaseOperator.execute and getattr(op, "start_trigger_args", None) is not None:
            return op._run_start_trigger(ctx)
        return op.execute(ctx)
    except _TaskDeferred as d:
        return d.result


def af_data(x):
    """The value a downstream task sees: None for a skipped task, the chosen ids for a branch, the flag for a short-circuit."""
    if isinstance(x, (Skipped, Failed, UpstreamFailed)):
        return None
    if isinstance(x, _BranchStr):
        return str(x)
    if isinstance(x, _BranchList):
        return list(x)
    return x


# ---- provider operators (provider_ops.py) -----------------------------------------------------------------------------------
import re as _re


def _envname(conn_id):
    return _re.sub(r"\W", "_", conn_id).upper()


def _need_env(name, what):
    value = os.environ.get(name)
    if not value:
        raise dg.Failure(description=f"{what}: set the environment variable {name} (the Airflow connection's value is not copied by the conversion)")
    return value


def _http_session(conn_id):
    import requests
    e = _envname(conn_id)
    session = requests.Session()
    if os.environ.get(e + "_LOGIN"):
        session.auth = (os.environ[e + "_LOGIN"], os.environ.get(e + "_PASSWORD", ""))
    if os.environ.get(e + "_AUTH_HEADER"):
        session.headers["Authorization"] = os.environ[e + "_AUTH_HEADER"]
    if os.environ.get(e + "_HEADERS"):
        session.headers.update(json.loads(os.environ[e + "_HEADERS"]))
    return session


def _base_from_airflow_conn_env(conn_id):
    """The base URL from Airflow's own connection variable (`AIRFLOW_CONN_<ID>=http://host:port`), which a migrated deployment often still has: scheme, host and port (credentials stay out of the URL)."""
    uri = os.environ.get("AIRFLOW_CONN_" + _envname(conn_id))
    if not uri or "://" not in uri:
        return None
    from urllib.parse import urlsplit
    u = urlsplit(uri)
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port else "")


def _http_url(conn_id, endpoint):
    """HttpHook.url_from_endpoint: the connection's base URL and the endpoint joined with exactly one slash."""
    base = os.environ.get(_envname(conn_id) + "_BASE_URL") or _base_from_airflow_conn_env(conn_id) or _need_env(_envname(conn_id) + "_BASE_URL", f"HTTP connection {conn_id}")
    if base and not base.endswith("/") and endpoint and not endpoint.startswith("/"):
        return base + "/" + endpoint
    if base and base.endswith("/") and endpoint and endpoint.startswith("/"):
        return base + endpoint[1:]
    return (base or "") + (endpoint or "")


def _http_send(conn_id, method, endpoint, data, headers, options):
    """HttpHook.run: GET sends the data as query parameters, other methods as the body; HTTP errors fail unless check_response is false."""
    import requests
    session = _http_session(conn_id)
    url = _http_url(conn_id, endpoint)
    method = method.upper()
    if method == "GET":
        req = requests.Request(method, url, params=data, headers=headers)
    elif method == "HEAD":
        req = requests.Request(method, url, headers=headers)
    else:
        req = requests.Request(method, url, data=data, headers=headers)
    prepped = session.prepare_request(req)
    settings = session.merge_environment_settings(prepped.url, proxies={}, stream=None, verify=options.get("verify"), cert=None)
    response = session.send(prepped, timeout=options.get("timeout"), allow_redirects=options.get("allow_redirects", True), **settings)
    if options.get("check_response", True):
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError:
            raise dg.Failure(description=f"{response.status_code}:{response.reason}", metadata={"url": url, "body": response.text[:2000]})
    return response


def http_run(context, conn_id, method, endpoint, data=None, headers=None, options=None, log_response=False):
    """HttpOperator.execute: the response body is the task's value."""
    response = _http_send(conn_id, method, endpoint, data, headers, options or {})
    if log_response:
        context.log.info(response.text)
    return response.text


def http_resource_call(resource, method, endpoint, data=None, headers=None, options=None, log=None):
    """HttpOperator.execute through the registry's http_resource (`resource.request`): the connection's base URL and auth live in the resource.
    A GET sends dict data as the query string (`params`), other methods send a form body (a dict) or the text as given; the body text is returned."""
    import urllib.parse
    options = options or {}
    method = method.upper()
    path, params, body, hdrs = endpoint or "", None, None, dict(headers or {})
    if method == "GET":
        if isinstance(data, dict):
            params = data
        elif data:
            path += ("&" if "?" in path else "?") + (urllib.parse.urlencode(data) if isinstance(data, list) else str(data))
    elif method != "HEAD" and data is not None:
        if isinstance(data, (dict, list)):
            body = urllib.parse.urlencode(data)
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            body = data
    result = resource.request(method, path, headers=hdrs or None, params=params, body=body, timeout_seconds=options.get("timeout"), raise_on_failure=options.get("check_response", True))
    if log is not None:
        log.info(result.body)
    return result.body


def http_poke(conn_id, method, endpoint, params, headers, options, allowed_codes, response_check_src=None, response_check_name=None):
    """HttpSensor.poke: true once the request succeeds (and `response_check(response)` is true, when the DAG gave one); the allowed error codes (404 by default) mean not yet."""
    try:
        response = _http_send(conn_id, method, endpoint, params, headers, options or {})
    except dg.Failure as e:
        if str(e.description).startswith(tuple(allowed_codes)):
            return False
        raise
    if response_check_src:                                 # the DAG's own check, carried as source (its names were checked at conversion: builtins, json, re, datetime, math only)
        import datetime
        import json
        import math
        import re
        ns = {"json": json, "re": re, "datetime": datetime, "math": math}
        exec(response_check_src, ns)                       # noqa: S102
        return bool(ns[response_check_name](response))
    return True


def _split_sql(text):
    try:
        import sqlparse
    except ImportError:
        raise dg.Failure(description="split_statements=True needs the sqlparse package (pip install sqlparse)")
    return [s for s in sqlparse.split(text) if s.strip()]


_SQL_DIALECT = {"postgres": "postgresql", "postgresql": "postgresql", "redshift": "postgresql", "mysql": "mysql", "mariadb": "mysql", "mssql": "mssql", "sqlite": "sqlite", "oracle": "oracle"}


def _airflow_conn_parts(conn_id):
    """The parts of Airflow's own connection variable (`AIRFLOW_CONN_<ID>`, URI or JSON) a SQL step compares with its URL, or None when the variable is not set."""
    raw = os.environ.get("AIRFLOW_CONN_" + _envname(conn_id))
    if not raw:
        return None
    if raw.lstrip().startswith("{"):
        d = json.loads(raw)
        return {"scheme": str(d.get("conn_type") or ""), "host": d.get("host") or "", "port": d.get("port"), "database": d.get("schema") or "", "user": d.get("login") or "", "password": d.get("password") or ""}
    from urllib.parse import unquote, urlsplit
    u = urlsplit(raw)
    return {"scheme": u.scheme.replace("-", "_"), "host": unquote(u.hostname or ""), "port": u.port, "database": unquote(u.path[1:]) if u.path else "", "user": unquote(u.username or ""), "password": unquote(u.password or "")}


def _sql_url(conn_id):
    """The SQLAlchemy URL of a SQL connection. One Airflow connection can reach the converted code through two variables: callables (`Connection.get`, `BaseHook.get_connection`) read AIRFLOW_CONN_<ID>,
    SQL steps read <ID>_URL. When both are set they must agree (scheme, host, port, database, user, password: the names of any that differ are reported, never the values) or the step fails;
    when only AIRFLOW_CONN_<ID> is set the URL is built from it, so one variable can be the single source of truth."""
    e = _envname(conn_id)
    url = os.environ.get(e + "_URL")
    parts = _airflow_conn_parts(conn_id)
    if url and parts:
        from sqlalchemy.engine import make_url
        u = make_url(url)
        mine = {"scheme": _SQL_DIALECT.get(u.drivername.split("+")[0], u.drivername.split("+")[0]), "host": u.host or "", "port": u.port, "database": u.database or "", "user": u.username or "", "password": u.password or ""}
        theirs = {**parts, "scheme": _SQL_DIALECT.get(parts["scheme"], parts["scheme"])}
        sqlite = mine["scheme"] == "sqlite"
        diff = [k for k in ("scheme", "host", "port", "database", "user", "password")
                if theirs[k] not in ("", None) and mine[k] not in ("", None) and (str(mine[k]).strip("/") != str(theirs[k]).strip("/") if sqlite and k == "database" else str(mine[k]) != str(theirs[k]))
                and not (sqlite and k in ("host", "port", "user", "password"))]
        if diff:
            raise dg.Failure(description=f"SQL connection {conn_id}: {e}_URL (read by SQL steps) and AIRFLOW_CONN_{e} (read by callables) disagree on {diff}: set one of them, or make them the same connection")
        return url
    if url:
        return url
    if parts:
        from sqlalchemy.engine import URL
        dialect = _SQL_DIALECT.get(parts["scheme"])
        if dialect is None:
            raise dg.Failure(description=f"SQL connection {conn_id}: AIRFLOW_CONN_{e} has the connection type {parts['scheme']!r}, which has no SQLAlchemy dialect mapping here: set {e}_URL")
        if dialect == "sqlite":                              # Airflow keeps a SQLite file in the connection's host (or schema), SQLAlchemy in the database part
            return URL.create("sqlite", database=parts["host"] or parts["database"] or None).render_as_string(hide_password=False)
        return URL.create(dialect, username=parts["user"] or None, password=parts["password"] or None, host=parts["host"] or None, port=parts["port"], database=parts["database"] or None).render_as_string(hide_password=False)
    return _need_env(e + "_URL", f"SQL connection {conn_id} (or AIRFLOW_CONN_{e})")


def sql_run(context, conn_id, statements, parameters=None, autocommit=False, split=False):
    """DbApiHook.run through a SQLAlchemy URL: every statement gets the parameters; one transaction committed at the end, or each statement committed when
    autocommit is set. Returns the rows (as lists) of the last statement that returned any, which is what the operator pushes."""
    from sqlalchemy import create_engine
    url = _sql_url(conn_id)
    stmts = []
    for s in statements:
        stmts += _split_sql(s) if split else [s]
    engine = create_engine(url)
    rows = None
    try:
        with engine.connect() as conn:                     # an explicit transaction: SQLAlchemy 1.4 connections have no commit method (SQLAlchemy 2 only), and the Airflow environment's own pin may be 1.4
            trans = conn.begin()
            try:
                for s in stmts:
                    context.log.info(f"Running statement: {s[:500]}")
                    cur = conn.exec_driver_sql(s, parameters) if parameters else conn.exec_driver_sql(s)
                    if cur.returns_rows:
                        rows = [list(r) for r in cur.fetchall()]
                    if autocommit:
                        trans.commit()
                        trans = conn.begin()
                trans.commit()
            except BaseException:
                trans.rollback()
                raise
    finally:
        engine.dispose()
    return rows


def _addresses(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in _re.split(r"[,;]", v) if x.strip()]
    return list(v)


def send_email(context, conn_id, to, subject, html, files, cc, bcc, from_email, mime_subtype, mime_charset, custom_headers):
    """EmailOperator through smtplib (airflow.utils.email.send_email_smtp): one HTML part, files attached by name, Bcc kept out of the headers."""
    import smtplib
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formatdate
    e = _envname(conn_id)
    host = _need_env(e + "_HOST", f"SMTP connection {conn_id}")
    sender = from_email or _need_env(e + "_FROM", f"SMTP connection {conn_id} (no from_email on the operator)")
    to, cc, bcc = _addresses(to), _addresses(cc), _addresses(bcc)
    msg = MIMEMultipart(mime_subtype)
    msg["Subject"], msg["From"], msg["To"], msg["Date"] = subject, sender, ", ".join(to), formatdate(localtime=True)
    if cc:
        msg["Cc"] = ", ".join(cc)
    for k, v in (custom_headers or {}).items():
        msg[k] = v
    msg.attach(MIMEText(html, "html", mime_charset))
    for path in files or []:
        with open(path, "rb") as f:
            part = MIMEApplication(f.read(), Name=os.path.basename(path))
        part["Content-Disposition"] = f'attachment; filename="{os.path.basename(path)}"'
        msg.attach(part)
    port = int(os.environ.get(e + "_PORT") or 25)
    on = lambda name: os.environ.get(name, "").lower() in ("1", "true", "yes")
    smtp = (smtplib.SMTP_SSL if on(e + "_SSL") else smtplib.SMTP)(host, port)
    try:
        if on(e + "_STARTTLS"):
            smtp.starttls()
        if os.environ.get(e + "_USER"):
            smtp.login(os.environ[e + "_USER"], os.environ.get(e + "_PASSWORD", ""))
        smtp.sendmail(sender, to + cc + bcc, msg.as_string())
    finally:
        smtp.quit()
    context.log.info(f"Sent an email to {len(to + cc + bcc)} recipient(s)")


def slack_webhook_post(context, conn_id, payload, timeout=None):
    """SlackWebhookOperator: POST the message as JSON to the webhook URL; any other status than 200 fails."""
    import requests
    url = _need_env(_envname(conn_id) + "_WEBHOOK_URL", f"Slack webhook connection {conn_id}")
    resp = requests.post(url, json=payload, timeout=timeout or 30)
    if resp.status_code != 200:
        raise dg.Failure(description=f"Slack webhook returned {resp.status_code}", metadata={"body": resp.text[:500]})


def k8s_pod_run(context, *, kube_context=None, **kw):
    """KubernetesPodOperator through dagster-k8s: run the image as a Kubernetes Job, wait for it, stream its logs into the run log.
    (PipesK8sClient needs a container that speaks the Pipes protocol; a pod operator's image usually does not.)"""
    from dagster_k8s import execute_k8s_job
    kw = {k: v for k, v in kw.items() if v is not None}
    if kube_context is not None:
        kw["_kubeconfig_file_context"] = kube_context
    execute_k8s_job(context=context, **kw)


def dbt_cloud_run(context, resource, job_id, cause, steps_override, schema_override, extra, wait=True, poll_interval=60.0, poll_timeout=None):
    """DbtCloudRunJobOperator through dagster-dbt's client. The resource is built with disable_schedule_on_trigger=False: the operator never touches the job's schedule."""
    client = resource.get_dbt_client()
    body = {k: v for k, v in {"cause": cause or "Triggered via Dagster", "steps_override": steps_override, "schema_override": schema_override}.items() if v is not None}
    body.update(extra or {})
    job_id = int(job_id)
    if not wait:
        return client.run_job(job_id, **body)["id"]
    run = client.run_job(job_id, **body)
    client.poll_run(run["id"], poll_interval=poll_interval, poll_timeout=poll_timeout)
    return run["id"]


def airbyte_sync(context, resource, connection_id, wait=True, poll_interval=3.0, poll_timeout=3600.0):
    """AirbyteTriggerSyncOperator through dagster-airbyte: start the sync, poll until it ends (unless asynchronous); the job id is the value."""
    if not wait:
        return resource.start_sync(connection_id)["job"]["id"]
    return resource.sync_and_poll(connection_id, poll_interval=poll_interval, poll_timeout=poll_timeout).job_details["job"]["id"]


def fivetran_sync(context, resource, connector_id, poll_interval=15.0, poll_timeout=None):
    """FivetranOperator through dagster-fivetran: sync the connector and poll until it ends (the resource sets the connector to manual scheduling, as the operator does)."""
    resource.sync_and_poll(connector_id, poll_interval=poll_interval, poll_timeout=poll_timeout)


def af_client(resource):
    """What a step gets for `context.resources.<key>` is not always the configured resource: dagster-databricks, dagster-gcp (GCS) and dagster-aws hand the step the CLIENT they build
    (a `DatabricksClient`, a `storage.Client`, a boto3 client) and only a plain resource (dagster-slack) still has `get_client()`. Use `get_client()` when it is there, else the object itself."""
    return resource.get_client() if hasattr(resource, "get_client") else resource


def af_bq_client(resource):
    """A context manager for a BigQuery client from whatever the step was given: dagster-gcp's BigQueryResource attaches a GENERATOR that yields the open client (close it to release the
    client), a plain resource has the `get_client()` context manager, and a bare client is used as it is."""
    import contextlib
    import inspect

    @contextlib.contextmanager
    def cm():
        if inspect.isgenerator(resource):
            client = next(resource)
            try:
                yield client
            finally:
                resource.close()
        elif hasattr(resource, "get_client"):
            with resource.get_client() as client:
                yield client
        else:
            yield resource
    return cm()


def databricks_run(context, resource, path, body, wait=True, poll_interval=30.0):
    """DatabricksRunNowOperator / DatabricksSubmitRunOperator: POST the same JSON body to the Jobs API, then wait for the run to finish; the run id is the value."""
    client = af_client(resource)
    run_id = client.workspace_client.api_client.do("POST", path, body=body)["run_id"]
    context.log.info(f"Databricks run {run_id} started")
    if wait:
        client.wait_for_run_to_complete(logger=context.log, databricks_run_id=run_id, poll_interval_sec=poll_interval, max_wait_time_sec=604800, verbose_logs=True)
    return run_id


# ---- more provider operators (provider_ops_more.py) -----------------------------------------------------------------------------
def slack_api_post(resource, channel, text, username, icon_url, attachments, blocks):
    """chat.postMessage through the SlackResource's client (SlackAPIPostOperator calls the same Web API method)."""
    kw = {k: v for k, v in {"channel": channel, "text": text, "username": username, "icon_url": icon_url, "attachments": attachments, "blocks": blocks}.items() if v is not None}
    resp = af_client(resource).chat_postMessage(**kw)
    if not resp["ok"]:
        raise dg.Failure(description=f"Slack API error: {resp.get('error')}")


def s3_key_exists(client, bucket_key, bucket_name, wildcard):
    """S3KeySensor: True when the key (or any key matching the wildcard) exists; a list of keys must all exist."""
    import fnmatch
    keys = [bucket_key] if isinstance(bucket_key, str) else list(bucket_key)
    for k in keys:
        b, key = s3_bucket_key(bucket_name, k)
        if wildcard:
            prefix = key.split("*")[0].split("?")[0].split("[")[0]
            found = False
            for page in client.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=prefix):
                if any(fnmatch.fnmatch(o["Key"], key) for o in page.get("Contents", [])):
                    found = True
                    break
            if not found:
                return False
        elif not _s3_head(client, b, key):
            return False
    return True


def s3_list_prefixes(client, bucket, prefix=None, delimiter=None):
    """S3ListPrefixesOperator: the common prefixes under `prefix` (S3Hook.list_prefixes)."""
    out = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix or "", Delimiter=delimiter or ""):
        out += [p["Prefix"] for p in page.get("CommonPrefixes", [])]
    return out


def gcs_upload(resource, src, dst, bucket, mime_type=None):
    """LocalFilesystemToGCSOperator: a file (or every file of a directory) to gs://bucket/dst."""
    import os
    client = af_client(resource)
    b = client.bucket(bucket)
    if os.path.isdir(src):
        for root, _, files in os.walk(src):
            for f in files:
                p = os.path.join(root, f)
                b.blob((dst or "") + os.path.relpath(p, src)).upload_from_filename(p, content_type=mime_type)
    else:
        b.blob(dst or os.path.basename(src)).upload_from_filename(src, content_type=mime_type)


def gcs_download(resource, bucket, object_name, filename):
    af_client(resource).bucket(bucket).blob(object_name).download_to_filename(filename)
    return filename


def gcs_list(resource, bucket, prefix=None, delimiter=None, match_glob=None):
    kw = {k: v for k, v in {"prefix": prefix, "delimiter": delimiter, "match_glob": match_glob}.items() if v}
    return [b.name for b in af_client(resource).list_blobs(bucket, **kw)]


def gcs_delete(resource, bucket, objects=None, prefix=None):
    client = af_client(resource)
    names = [objects] if isinstance(objects, str) else list(objects) if objects else [b.name for b in client.list_blobs(bucket, prefix=prefix)]
    for n in names:
        client.bucket(bucket).blob(n).delete()


def gcs_create_bucket(resource, bucket, location="US", project=None):
    """GCSCreateBucketOperator (name and location only): create the bucket; an existing bucket of that name is left as it is (the hook's `create_bucket` logs and continues on a conflict)."""
    client = af_client(resource)
    try:
        client.create_bucket(bucket, location=location, project=project)
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ != "Conflict":
            raise


def gcs_delete_bucket(resource, bucket, force=True):
    """GCSDeleteBucketOperator: delete the bucket (with its objects when `force`)."""
    af_client(resource).bucket(bucket).delete(force=force)


def s3_create_bucket(client, bucket, region=None):
    """S3CreateBucketOperator: create the bucket unless it exists (S3Hook.create_bucket checks first); outside us-east-1 the location constraint is the region."""
    try:
        client.head_bucket(Bucket=bucket)
        return
    except Exception:  # noqa: BLE001
        pass
    kw = {"CreateBucketConfiguration": {"LocationConstraint": region}} if region and region != "us-east-1" else {}
    client.create_bucket(Bucket=bucket, **kw)


def s3_delete_bucket(client, bucket, force=False):
    """S3DeleteBucketOperator: delete the bucket; with `force` empty it first (every key, then every version)."""
    if force:
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                client.delete_objects(Bucket=bucket, Delete={"Objects": objs})
    client.delete_bucket(Bucket=bucket)


def gcs_exists(resource, bucket, obj):
    return af_client(resource).bucket(bucket).blob(obj).exists()


def ssh_run(resource, command, timeout=None):
    """SSHOperator: run the command, fail on a non-zero exit status, the value is stdout."""
    with resource.get_connection() as client:
        _, stdout, stderr = client.exec_command(command, timeout=timeout)
        out, err = stdout.read().decode(errors="replace"), stderr.read().decode(errors="replace")
        status = stdout.channel.recv_exit_status()
    if status != 0:
        raise dg.Failure(description=f"SSH command exited with status {status}", metadata={"stderr": err[-4000:]})
    return out


def docker_run(image, command, environment, docker_url, network_mode, user, working_dir, tty, entrypoint, remove, force_pull):
    """DockerOperator: run the image to completion, stream its logs, fail on a non-zero exit code; the value is the last log line (Airflow pushes it)."""
    import docker
    client = docker.DockerClient(base_url=docker_url)
    if force_pull:
        client.images.pull(image)
    c = client.containers.run(image, command, environment=environment or None, network_mode=network_mode, user=user, working_dir=working_dir, tty=tty, entrypoint=entrypoint, detach=True)
    try:
        res = c.wait()
        logs = c.logs().decode(errors="replace") if hasattr(c.logs(), "decode") else str(c.logs())
    finally:
        if remove:
            c.remove(force=True)
    code = res.get("StatusCode", 0) if isinstance(res, dict) else int(res)
    if code != 0:
        raise dg.Failure(description=f"docker container exited with code {code}", metadata={"logs": logs[-4000:]})
    lines = logs.strip().splitlines()
    return lines[-1] if lines else None


def lambda_invoke(function_name, payload, invocation_type="RequestResponse", qualifier=None, log_type=None, region=None):
    """LambdaInvokeFunctionOperator: boto3 `lambda.invoke`; a function error raises; the value is the response payload (JSON when it parses)."""
    import json as _json
    import boto3
    kw = {"FunctionName": function_name, "InvocationType": invocation_type}
    if payload is not None:
        kw["Payload"] = payload if isinstance(payload, (str, bytes)) else _json.dumps(payload)
    if qualifier:
        kw["Qualifier"] = qualifier
    if log_type:
        kw["LogType"] = log_type
    resp = boto3.client("lambda", region_name=region).invoke(**kw)
    body = resp["Payload"].read() if hasattr(resp.get("Payload"), "read") else resp.get("Payload")
    text = body.decode() if isinstance(body, bytes) else body
    if resp.get("FunctionError"):
        raise dg.Failure(description=f"Lambda function error: {resp['FunctionError']}", metadata={"payload": (text or "")[:4000]})
    try:
        return _json.loads(text) if text else None
    except ValueError:
        return text


def bigquery_query(resource, sql, use_legacy_sql=True, priority=None, location=None, project=None):
    """BigQueryInsertJobOperator with a query configuration: run the query and wait; the value is the job id."""
    from google.cloud import bigquery
    cfg = bigquery.QueryJobConfig(use_legacy_sql=use_legacy_sql, **({"priority": priority} if priority else {}))
    with af_bq_client(resource) as client:
        job = client.query(sql, job_config=cfg, location=location, project=project)
        job.result()
        return job.job_id


def spark_submit(conn_env, application, args, opts, env_vars, binary="spark-submit"):
    """SparkSubmitOperator: build the spark-submit command line as the Spark hook does and run it; the exit code decides."""
    import os
    import subprocess
    cmd = [binary, "--master", os.environ.get(conn_env + "_MASTER", "yarn")]
    dm = opts.get("deploy_mode") or os.environ.get(conn_env + "_DEPLOY_MODE")
    for k, v in (opts.get("conf") or {}).items():
        cmd += ["--conf", f"{k}={v}"]
    flags = {"jars": "--jars", "packages": "--packages", "exclude_packages": "--exclude-packages", "repositories": "--repositories", "py_files": "--py-files", "files": "--files", "archives": "--archives",
             "driver_class_path": "--driver-class-path", "total_executor_cores": "--total-executor-cores", "executor_cores": "--executor-cores", "executor_memory": "--executor-memory",
             "driver_memory": "--driver-memory", "num_executors": "--num-executors", "queue": "--queue", "name": "--name", "java_class": "--class"}
    for k, flag in flags.items():
        if opts.get(k) not in (None, "", [], {}):
            cmd += [flag, str(opts[k])]
    if dm:
        cmd += ["--deploy-mode", dm]
    if opts.get("verbose"):
        cmd.append("--verbose")
    cmd.append(application)
    cmd += [str(x) for x in (args or [])]
    proc = subprocess.run(cmd, env={**os.environ, **{str(k): str(v) for k, v in (env_vars or {}).items()}}, capture_output=True, text=True)
    if proc.returncode != 0:
        raise dg.Failure(description=f"spark-submit exited {proc.returncode}", metadata={"stderr": proc.stderr[-4000:], "command": " ".join(cmd)})
    return proc.stdout[-2000:]


# ---- provider hooks that only wrap boto3 / requests, for callables that construct them ------------------------------------------------
class AwsBaseHook:
    """AwsBaseHook / AwsGenericHook (and the hooks built on them) as boto3 calls: the AIRFLOW_CONN_<ID> connection (login = access key, password = secret key, extra = region_name,
    endpoint_url, aws_session_token, profile_name, config_kwargs) is turned into a boto3 session. A connection id that is not defined means boto3's default credential chain, as in
    Airflow (which only logs a warning). Not mirrored, and loud: assume-role connections (role_arn), `verify` other than None, deferrable clients."""

    def __init__(self, aws_conn_id="aws_default", verify=None, region_name=None, client_type=None, resource_type=None, config=None, **kwargs):
        if kwargs:
            raise NotImplementedError(f"AwsBaseHook arguments not mirrored: {sorted(kwargs)}")
        if verify is not None:
            raise NotImplementedError("AwsBaseHook(verify=...) is not mirrored")
        self.aws_conn_id, self._region_name, self._client_type, self._resource_type, self._config = aws_conn_id, region_name, client_type, resource_type, config
        self._session = None

    @property
    def conn_config(self):
        """The connection as Airflow's AwsConnectionWrapper shows it: the credentials, region, endpoint and the extra dict."""
        try:
            conn = Connection.get(self.aws_conn_id) if self.aws_conn_id else None
        except AirflowNotFoundException:
            conn = None
        extra = conn.extra_dejson if conn is not None else {}
        if extra.get("role_arn"):
            raise NotImplementedError("AWS connection with role_arn (assume role) is not mirrored: configure the role in the boto3 default chain (AWS_ROLE_ARN / a profile) instead")
        return types.SimpleNamespace(
            aws_access_key_id=(conn.login if conn is not None else None) or extra.get("aws_access_key_id"),
            aws_secret_access_key=(conn.password if conn is not None else None) or extra.get("aws_secret_access_key"),
            aws_session_token=extra.get("aws_session_token"), region_name=self._region_name or extra.get("region_name"), endpoint_url=extra.get("endpoint_url"),
            profile_name=extra.get("profile_name"), config_kwargs=extra.get("config_kwargs") or {}, extra_config=extra, conn_id=self.aws_conn_id)

    @property
    def region_name(self):
        return self.conn_config.region_name

    def get_session(self, region_name=None):
        import boto3
        c = self.conn_config
        return boto3.session.Session(aws_access_key_id=c.aws_access_key_id, aws_secret_access_key=c.aws_secret_access_key, aws_session_token=c.aws_session_token,
                                     region_name=region_name or c.region_name, profile_name=c.profile_name if not c.aws_access_key_id else None)

    def _botocore_config(self, config):
        if config is not None or self.conn_config.config_kwargs:
            from botocore.config import Config
            return config if config is not None else Config(**self.conn_config.config_kwargs)
        return None

    def get_client_type(self, client_type=None, region_name=None, config=None, deferrable=False):
        if deferrable:
            raise NotImplementedError("deferrable AWS clients are not mirrored")
        name = client_type or self._client_type
        if not name:
            raise ValueError("client_type is required")
        return self.get_session(region_name).client(name, endpoint_url=self.conn_config.endpoint_url, config=self._botocore_config(config or self._config))

    def get_resource_type(self, resource_type=None, region_name=None, config=None):
        name = resource_type or self._resource_type
        if not name:
            raise ValueError("resource_type is required")
        return self.get_session(region_name).resource(name, endpoint_url=self.conn_config.endpoint_url, config=self._botocore_config(config or self._config))

    get_resource = get_resource_type

    @property
    def conn(self):
        if self._client_type:
            return self.get_client_type()
        if self._resource_type:
            return self.get_resource_type()
        raise ValueError("AwsBaseHook.conn needs client_type or resource_type; use get_client_type(...) / get_resource_type(...)")

    def get_conn(self):
        return self.conn

    def get_credentials(self, region_name=None):
        return self.get_session(region_name).get_credentials()

    def test_connection(self):
        try:
            self.get_session().client("sts", endpoint_url=self.conn_config.endpoint_url).get_caller_identity()
            return True, "Connection successfully tested"
        except Exception as e:  # noqa: BLE001
            return False, str(e)


class AwsGenericHook(AwsBaseHook):
    pass


for _cls in (AwsBaseHook, AwsGenericHook):          # a hook prints as `<airflow.providers.amazon.aws.hooks.base_aws.AwsGenericHook object at ...>`: keep the class path callables may print or log
    _cls.__module__ = "airflow.providers.amazon.aws.hooks.base_aws"


class HttpHook:
    """HttpHook on requests with the AIRFLOW_CONN_<ID> connection (host, schema, port, login, password, extra = headers). `run` mirrors the hook: GET sends data as the query,
    other methods as the body, and an HTTP error status raises unless `extra_options={"check_response": False}`."""

    def __init__(self, method="POST", http_conn_id="http_default", auth_type=None, tcp_keep_alive=True, **kwargs):
        if auth_type is not None or kwargs:
            raise NotImplementedError(f"HttpHook arguments not mirrored: {sorted(({'auth_type': auth_type} if auth_type is not None else {}) | kwargs)}")
        self.method, self.http_conn_id, self.base_url = method.upper(), http_conn_id, ""

    def get_conn(self, headers=None):
        import requests
        c = Connection.get(self.http_conn_id)
        session = requests.Session()
        host = c.host or ""
        schema = c.schema or "http"
        self.base_url = (host if "://" in host else f"{schema}://{host}") + (f":{c.port}" if c.port else "")
        if c.login:
            session.auth = (c.login, c.password or "")
        session.headers.update(c.extra_dejson.get("headers", {k: v for k, v in c.extra_dejson.items() if isinstance(v, str)}) if c.extra else {})
        session.headers.update(headers or {})
        return session

    def url_from_endpoint(self, endpoint):
        if self.base_url and not self.base_url.endswith("/") and endpoint and not endpoint.startswith("/"):
            return self.base_url + "/" + endpoint
        if self.base_url and self.base_url.endswith("/") and endpoint and endpoint.startswith("/"):
            return self.base_url + endpoint[1:]
        return (self.base_url or "") + (endpoint or "")

    def run(self, endpoint=None, data=None, headers=None, extra_options=None, **request_kwargs):
        import requests
        opts = extra_options or {}
        session = self.get_conn(headers)
        url = self.url_from_endpoint(endpoint)
        if self.method == "GET":
            req = requests.Request(self.method, url, params=data, headers=headers, **request_kwargs)
        elif self.method == "HEAD":
            req = requests.Request(self.method, url, headers=headers, **request_kwargs)
        else:
            req = requests.Request(self.method, url, data=data, headers=headers, **request_kwargs)
        prepped = session.prepare_request(req)
        settings = session.merge_environment_settings(prepped.url, proxies=opts.get("proxies", {}), stream=opts.get("stream"), verify=opts.get("verify"), cert=opts.get("cert"))
        response = session.send(prepped, timeout=opts.get("timeout"), allow_redirects=opts.get("allow_redirects", True), **settings)
        if opts.get("check_response", True):
            response.raise_for_status()
        return response


HttpHook.__module__ = "airflow.providers.http.hooks.http"

DBT_DIR = 'dbt'                  # where the dbt projects live inside this package (convert_ir.py --dbt-dir)


def run_dbt(context, project, args, profile=None, target=None, profiles_dir=None, global_flags=()):
    """One dbt command, as a Cosmos operator ran it: `dagster_dbt.DbtCliResource` in the project directory, the failure raised."""
    from pathlib import Path
    from dagster_dbt import DbtCliResource
    root = Path(__file__).resolve().parent
    res = DbtCliResource(project_dir=str(root / DBT_DIR / project), profiles_dir=str(root / profiles_dir) if profiles_dir else None, profile=profile, target=target,
                         global_config_flags=list(global_flags))
    inv = res.cli(list(args), raise_on_error=True)
    inv.wait()
    context.log.info("dbt " + " ".join(args) + " finished")


# ---- code run in another environment (isolation_ops.py) ----------------------------------------------------------------------------------------------
def af_with_env(fn, env_vars):
    """A virtualenv task's `env_vars`, set for the call (the callable runs in-process, so the variables are put back afterwards)."""
    import functools
    import os

    @functools.wraps(fn)
    def run(*args, **kwargs):
        old = {k: os.environ.get(k) for k in env_vars}
        os.environ.update({k: str(v) for k, v in env_vars.items()})
        try:
            return fn(*args, **kwargs)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    return run


def af_typed_result(fn):
    """The op of a graph form that ran a Pipes session: Dagster then wants the op's result as an Output, whatever the body did with the value (branch, guard, skip)."""
    import functools

    @functools.wraps(fn)
    def run(context, *args, **kwargs):
        return dg.Output(fn(context, *args, **kwargs))
    return run


def af_pipes_run(context, spec, args, kwargs, keep=True, op=False):
    """Run a task's function in another environment through Dagster Pipes and hand back its return value.
    external: PipesSubprocessClient with a pre-built interpreter (the Airflow `python`, or the environment variable `spec['python_env']`); docker: PipesDockerClient;
    k8s: PipesK8sClient. The arguments go as Pipes `extras` and must be JSON; the function's return value comes back as a custom message and is recorded as the
    asset's value (`keep`) and as the metadata `airflow/return_value`. A missing interpreter fails loudly: it never falls back to the current one."""
    import os
    import shutil
    name = spec["name"]
    try:
        extras = json.loads(json.dumps({"args": list(args), "kwargs": dict(kwargs)}))
    except TypeError as e:
        raise dg.Failure(description=f"{name}: the arguments cannot be passed to the other environment: Dagster Pipes extras are JSON only ({e}); Airflow pickled them") from e
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), spec["script"])
    if spec["kind"] == "external":
        py = os.environ.get(spec["python_env"]) or spec.get("python")
        if not py or not (os.path.exists(py) or shutil.which(py)):
            raise dg.Failure(description=f"the interpreter for {name} ({py!r}) is missing: build it (with dagster-pipes and the function's packages) and set {spec['python_env']}; not falling back to the current interpreter")
        res = dg.PipesSubprocessClient().run(command=[py, path], context=context, extras=extras, env=spec.get("env") or None)
    else:
        with open(path) as f:
            command = [spec["python"], "-c", f.read()]
        if spec["kind"] == "docker":
            from dagster_docker import PipesDockerClient
            res = PipesDockerClient().run(context=context, image=spec["image"], command=command, env=spec.get("env") or None, extras=extras,
                                          container_kwargs=spec.get("container_kwargs") or None)
        else:
            from dagster_k8s import PipesK8sClient
            res = PipesK8sClient(**(spec.get("client") or {})).run(context=context, image=spec["image"], command=command, namespace=spec.get("namespace"),
                                                                    env=spec.get("env") or None, extras=extras, base_pod_meta=spec.get("base_pod_meta"))
    msgs = [m for m in res.get_custom_messages() if isinstance(m, dict) and "return_value" in m]
    if not msgs:
        raise dg.Failure(description=f"{name} ended without reporting a return value (the wrapper script reports it as the last step)")
    value = msgs[-1]["return_value"]
    meta = {} if value is None else {"airflow/return_value": (dg.MetadataValue.json(value) if isinstance(value, (dict, list)) else value)}
    if op:                                                  # a graph form: the op returns the value (af_typed_result wraps it), the metadata goes on its output
        if meta:
            context.add_output_metadata(meta)
        return value
    return dg.Output(value, metadata=meta) if keep else dg.MaterializeResult(metadata=meta)      # an asset that opened a Pipes session must return the event itself


def _latest_id(instance, event_type, **flt) -> int:
    recs = instance.get_event_records(dg.EventRecordsFilter(event_type=event_type, **flt), limit=1, ascending=False)
    return recs[0].storage_id if recs else 0


def previous_run_failed(context: dg.AssetExecutionContext) -> bool:
    """True when this step's latest STEP_FAILURE is newer than the asset's latest materialization. (A plain asset step failure emits no asset-level failure event in this Dagster, so the step event is read.)"""
    step = context.op_def.name                                           # a one-asset step is named after the asset
    failures = context.instance.get_event_records(dg.EventRecordsFilter(event_type=dg.DagsterEventType.STEP_FAILURE), limit=200, ascending=False)
    last_fail = next((r.storage_id for r in failures if r.event_log_entry.step_key == step), 0)
    return last_fail > _latest_id(context.instance, dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=context.asset_key)


def af_bash_command(ctx, fn):
    """`bash_command=fn`: Airflow calls fn(context=, jinja_env=) when it renders the task's fields and runs what it returns (a string; the result is not rendered again)."""
    import jinja2
    from jinja2.sandbox import SandboxedEnvironment
    token = _AF_CTX.set(ctx)
    try:
        out = fn(context=ctx, jinja_env=SandboxedEnvironment(undefined=jinja2.StrictUndefined, extensions=["jinja2.ext.do"]))
    finally:
        _AF_CTX.reset(token)
    if not isinstance(out, str):
        raise TypeError(f"the bash_command function {fn.__name__} returned {type(out).__name__}, not a command string (Airflow fails the task the same way)")
    return out


def af_hook(ctx, fn, kind, *result):
    """An operator's pre_execute(context) / post_execute(context, result): called with the rebuilt task context; outlet_events set inside are written as metadata on the asset."""
    token = _AF_CTX.set(ctx)
    try:
        fn(ctx, *result)
    finally:
        _AF_CTX.reset(token)
    if "outlet_events" in ctx:
        ctx["outlet_events"].flush()


def af_failed_steps(context, names):
    """The step names (own step: ``""``; others are siblings of it: an op of the same graph, or an asset step given as its key path) that failed in their latest run: a STEP_FAILURE newer than the last STEP_SUCCESS, or a materialization with airflow/state failed or upstream_failed (a graph op that failed is a successful step with that state)."""
    ctx = getattr(context, "op_execution_context", context)
    own = ctx.get_step_execution_context().step.key
    prefix = own.rsplit(".", 1)[0] + "." if "." in own else ""
    keys = {n: (own if n == "" else prefix + ("__".join(n) if isinstance(n, (list, tuple)) else n)) for n in names}

    def last(event_type):
        out = {}
        for r in ctx.instance.get_event_records(dg.EventRecordsFilter(event_type=event_type), limit=1000, ascending=False):
            out.setdefault(r.event_log_entry.step_key, r)
        return out
    fails, oks, mats = last(dg.DagsterEventType.STEP_FAILURE), last(dg.DagsterEventType.STEP_SUCCESS), last(dg.DagsterEventType.ASSET_MATERIALIZATION)

    def failed(k):
        """a graph op that failed is a SUCCESSFUL step whose materialization says airflow/state failed or upstream_failed (the failure-aware rejoin); a plain failed step is a STEP_FAILURE newer than its last success."""
        if k in fails and fails[k].storage_id > (oks[k].storage_id if k in oks else 0):
            return True
        if k in mats:
            m = mats[k].asset_materialization
            st = (m.metadata.get("airflow/state") if m else None)
            return getattr(st, "value", st) in ("failed", "upstream_failed")
        return False
    return [("this task" if n == "" else (n if isinstance(n, str) else "/".join(n))) for n, k in keys.items() if failed(k)]


def af_depends_on_past(context, downstream=(), graph=False):
    """depends_on_past=True (and wait_for_downstream=True: the direct downstream tasks too): Airflow WAITS until the previous run's instance succeeded or was skipped; here the step FAILS when that earlier step
    failed (waits become fails). A first run, or a run after a success, goes ahead."""
    if graph:
        if af_failed_steps(context, [""]):
            raise dg.Failure(description="depends_on_past: the previous run of this task did not succeed")
    elif previous_run_failed(context):
        raise dg.Failure(description="depends_on_past: the previous run of this task did not succeed")
    if downstream:
        blocked = af_failed_steps(context, list(downstream))
        if blocked:
            raise dg.Failure(description=f"wait_for_downstream: the previous run's downstream task(s) {', '.join(blocked)} did not succeed")
