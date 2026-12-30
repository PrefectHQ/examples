"""Build the YAML-defined DAGs in dags/factory/ with dag-factory.

Airflow only parses .py files that mention "dag" and "airflow", so this loader is
what turns the YAML into DAGs.
"""
from pathlib import Path

from dagfactory import load_yaml_dags

load_yaml_dags(globals_dict=globals(), dags_folder=str(Path(__file__).parent / "factory"), suffix=[".yml"])
