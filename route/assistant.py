"""Which language model reads written requests. Optional, chosen by the user, kept in the workspace."""
import json
import os
from pathlib import Path
import re
from urllib import request as http
from urllib.parse import urlsplit

LOCAL = (("Ollama", "http://127.0.0.1:11434/v1"), ("LM Studio", "http://127.0.0.1:1234/v1"),
         ("llama.cpp", "http://127.0.0.1:8080/v1"))
CLOSE = re.compile(r"localhost|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|\[::1\]|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+")


def check(url):
    """A usable base address. A key or board names never travel unencrypted beyond the local network."""
    parts = urlsplit(url.strip()) if isinstance(url, str) else None
    if not parts or parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query:
        raise ValueError("Enter the address of the model server, such as http://127.0.0.1:11434/v1.")
    if parts.scheme == "http" and not CLOSE.fullmatch(parts.hostname):
        raise ValueError("Use https for a model outside your own network.")
    return url.strip().rstrip("/")


class Settings:
    def __init__(self, folder, started_with=None):
        self.path = Path(folder) / "assistant.json"
        self.started_with = started_with   # Options given on the command line win and are not saved.

    def load(self):
        if self.started_with:
            return self.started_with
        try:
            saved = json.loads(self.path.read_text())
            return dict(endpoint=check(saved["endpoint"]), model=saved.get("model"), key=saved.get("key")) if saved.get("endpoint") else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def describe(self):
        now = self.load()
        return dict(endpoint=now["endpoint"] if now else "", model=(now or {}).get("model") or "", has_key=bool(now and now.get("key")),
                    fixed=bool(self.started_with), local=bool(now and CLOSE.fullmatch(urlsplit(now["endpoint"]).hostname or "")))

    def save(self, endpoint, model=None, key=None):
        """An empty address turns the feature off. ``key`` None keeps the saved key for the same address."""
        if self.started_with:
            raise ValueError("The model was chosen when ManuRouter was started. Restart it without --llm-url to change it here.")
        if not endpoint:
            self.path.unlink(missing_ok=True)
            return
        endpoint, now = check(endpoint), self.load() or {}
        if key is None and now.get("endpoint") == endpoint:
            key = now.get("key")
        if not all(v is None or isinstance(v, str) and len(v) < 500 for v in (model, key)):
            raise ValueError("The model name or key is not usable.")
        # The file holds the key in plain text, readable by this user only.
        handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w") as stream:
            json.dump(dict(endpoint=endpoint, model=model or None, key=key or None), stream)


def models(endpoint, key=None, timeout=4):
    headers = {"Authorization": "Bearer " + key} if key else {}
    with http.urlopen(http.Request(endpoint + "/models", headers=headers), timeout=timeout) as reply:
        return [str(m["id"]) for m in json.load(reply).get("data", [])][:50]


def nearby():
    """Model servers answering at the usual addresses on this computer."""
    found = []
    for name, endpoint in LOCAL:
        try:
            found.append(dict(name=name, endpoint=endpoint, models=models(endpoint, timeout=1.5)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return found
