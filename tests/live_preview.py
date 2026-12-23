"""Ubuntu integration fixture, intentionally separate from the production server."""

import argparse
import os
import time
from unittest.mock import Mock, patch

import uvicorn

from demo import dashboard, investigation
from eval.a2_study import Preview


class PreviewClient(Preview):
    _client = Mock()

    def complete(self, messages, json_mode=True):
        # Leave time to restore the lab while an LLM request is pending.
        time.sleep(2)
        return super().complete(messages, json_mode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--enable-faults", action="store_true", required=True)
    args = parser.parse_args()
    for name in ("LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"):
        os.environ[name] = "false"
    os.environ["VIETAPI_MODEL"] = "offline-test"
    with patch.object(investigation, "DeepSeekClient", lambda _: PreviewClient()):
        app = dashboard.create_app(True, args.enable_faults, vietapi_key="offline-test")
        uvicorn.run(app, host="127.0.0.1", port=8080)
