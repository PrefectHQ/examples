"""Rank locally with MiniLM. Send only one excerpt and the question to Claude."""

import json
from functools import cache
from http.client import HTTPSConnection

MODEL = "claude-opus-5-5"
EMBEDDER = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
QUESTION = "How long is the free trial if I sign up today?"
SYSTEM = (
    "You are a customer support assistant for Kite & Key. "
    "Answer using only the supplied excerpt. Use one short sentence and write numbers "
    "as digits. End with the exact source label in square brackets. "
    "If the excerpt does not answer the question, say you need to check with support."
)
OPTIONS = {"max_tokens": 512}


@cache
def encoder():
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download, try_to_load_from_cache
    from tokenizers import Tokenizer

    def locate(name):
        local = try_to_load_from_cache(EMBEDDER, name, revision=REVISION)
        if isinstance(local, str):
            return local
        return hf_hub_download(EMBEDDER, name, revision=REVISION)

    ort.disable_telemetry_events()
    tokenizer = Tokenizer.from_file(locate("tokenizer.json")).compile()
    session = ort.InferenceSession(
        locate("onnx/model.onnx"), providers=["CPUExecutionProvider"]
    )
    return tokenizer, session


def embed(texts):
    import numpy as np

    tokenizer, session = encoder()
    tokens = tokenizer.encode_batch(texts)
    mask = np.array([t.attention_mask for t in tokens], dtype=np.int64)
    inputs = {
        "input_ids": np.array([t.ids for t in tokens], dtype=np.int64),
        "attention_mask": mask,
        "token_type_ids": np.array([t.type_ids for t in tokens], dtype=np.int64),
    }
    hidden = session.run(None, {k.name: inputs[k.name] for k in session.get_inputs()})[
        0
    ]
    weights = mask[:, :, None]
    return ((hidden * weights).sum(axis=1) / weights.sum(axis=1)).tolist()


def claude(key):
    def chat(messages):
        body = {
            "model": MODEL,
            "system": messages[0]["content"],
            "messages": messages[1:],
            **OPTIONS,
        }
        conn = HTTPSConnection("api.anthropic.com", timeout=90)
        try:
            conn.request(
                "POST",
                "/v1/messages",
                json.dumps(body),
                headers={
                    "anthropic-version": "2023-06-01",
                    "x-api-key": key,
                    "content-type": "application/json",
                },
            )
            response = conn.getresponse()
            data = json.load(response)
            if response.status != 200:
                kind = data.get("error", {}).get("type", "unknown")
                raise RuntimeError(
                    f"Anthropic returned HTTP {response.status} ({kind})"
                )
        finally:
            conn.close()

        answer = "".join(b["text"] for b in data["content"] if b["type"] == "text")
        return answer, {k: data[k] for k in ("model", "stop_reason", "usage")}

    return chat
