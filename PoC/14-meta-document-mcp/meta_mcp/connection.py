"""An explicit, read-only job capability. No model-supplied hosts, paths or headers."""

import base64
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import httpx

from .package import DocumentError, unique_keys
from .workspace import Workspace, denied

PUBLIC_URL = "https://www.minslab.kr/poc/meta/api/work/bridge"
REF_FIELDS = ("job_id", "template_id", "version", "snapshot_id")


def load_connection(path):
    if not path:
        denied()
    with Path(path).open("rb") as stream:
        data = json.loads(stream.read(2048), object_pairs_hook=unique_keys)
    if (
        not isinstance(data, dict)
        or set(data) != {"target", "grant", *REF_FIELDS}
        or data["target"] not in ("local", "minslab")
        or type(data["version"]) is not int
        or not 1 <= data["version"] <= 9999
        or not all(
            isinstance(data[k], str) and re.fullmatch(pattern, data[k])
            for k, pattern in (
                ("job_id", "[0-9a-f]{32}"),
                ("grant", "[A-Za-z0-9_-]{43}"),
                ("template_id", "event|form-[0-9a-f]{64}"),
                ("snapshot_id", "[0-9a-f]{32}|"),
            )
        )
    ):
        denied()
    return data


class Connection:
    def __init__(self, path):
        self.data = None
        self.output = None
        try:
            self.data = load_connection(path)
        except (OSError, ValueError, RecursionError):
            pass

    @property
    def refs(self):
        return {k: self.data[k] for k in REF_FIELDS} if self.data else {}

    def request(self, tool, arguments):
        if not self.data:
            denied()
        req = {"job_id": self.data["job_id"], "tool": tool, "arguments": arguments}
        grant = self.data["grant"]
        try:
            if self.data["target"] == "local":
                return Workspace().execute("bridge", req, grant)
            with httpx.Client(trust_env=False, timeout=20, follow_redirects=False) as client:
                response = client.post(PUBLIC_URL, headers={"X-Meta-Token": grant}, json=req)
                if response.status_code not in (200, 403, 409, 422, 429):
                    response.raise_for_status()
                data = response.json()
                if data.get("ok") is not True or not response.is_success:
                    raise DocumentError(
                        data.get("code", "BUSY"),
                        data.get("message", "연결을 확인하세요."),
                        data.get("fields", []),
                    )
                return data
        except DocumentError:
            raise
        except (ValueError, OSError, sqlite3.Error, httpx.HTTPError):
            raise DocumentError("BUSY", "작업 저장소에 연결할 수 없습니다.") from None

    def generate(self, args):
        report = self.request("document_generate", args)
        content = base64.b64decode(report.pop("hwpx"), validate=True)
        digest = hashlib.sha256(content).hexdigest()
        if report["output_sha256"] != digest:
            raise DocumentError("OUTPUT_INVALID", "결과 파일의 검증값이 다릅니다.")
        self.output = (digest, args, content)
        return {**report, "file_ref": "metadoc://output/" + digest}

    def read(self, ref):
        output = self.output
        if not output or output[0] != ref:
            denied()
        self.request("metadata_validate", output[1])
        return output[2]
