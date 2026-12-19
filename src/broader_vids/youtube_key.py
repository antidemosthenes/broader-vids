import ctypes
import os
from pathlib import Path
import re
import tempfile

from broader_vids.http import AccessPaused

GUIDANCE = "Open Preferences → YouTube API and save a valid YouTube Data API v3 key."


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    @classmethod
    def wrap(cls, value):
        return cls(
            len(value), ctypes.cast(ctypes.create_string_buffer(value), ctypes.c_void_p)
        )


def dpapi(value, entropy, encrypt):
    if os.name != "nt":
        raise ValueError("YouTube key storage requires Windows.")
    operation = (
        ctypes.windll.crypt32.CryptProtectData
        if encrypt
        else ctypes.windll.crypt32.CryptUnprotectData
    )
    output = Blob()
    if not operation(
        ctypes.byref(Blob.wrap(value)),
        None,
        ctypes.byref(Blob.wrap(entropy)),
        None,
        None,
        1,
        ctypes.byref(output),
    ):
        raise ValueError(
            "Cannot access this Windows profile's YouTube key. " + GUIDANCE
        )
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(output.data, 0, output.size)
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


class Credentials:
    def __init__(self, root, protect=None):
        root = Path(root).resolve()
        self.path = root / "access/youtube/api-key.dat"
        self.entropy = ("broader-vids/youtube/" + os.path.normcase(str(root))).encode()
        self.protect = protect or dpapi

    def read(self):
        try:
            with self.path.open("rb") as file:
                data = file.read(8193)
            if len(data) > 8192:
                raise ValueError(GUIDANCE)
            return checked(self.protect(data, self.entropy, False).decode("ascii"))
        except (OSError, ValueError):
            raise AccessPaused(GUIDANCE) from None

    def save(self, key):
        data = self.protect(checked(key).encode(), self.entropy, True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=self.path.parent, delete_on_close=False
        ) as file:
            file.write(data)
            file.close()
            Path(file.name).replace(self.path)


def checked(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{16,256}", value.strip()
    ):
        raise ValueError("Enter a valid YouTube API key.")
    return value.strip()


def manage(root, action, value=None, *, credentials=None, validate=None):
    from broader_vids.youtube_api import test_key

    vault = credentials or Credentials(root)
    if action == "clear":
        vault.path.unlink(missing_ok=True)
        return {"configured": False}
    if action == "status" and not vault.path.exists():
        return {"configured": False}
    if action not in ("set", "status", "test"):
        raise ValueError("Unknown key operation.")
    try:
        key = checked(value) if action == "set" else vault.read()
        if action != "status":
            (validate or test_key)(key)
        if action == "set":
            vault.save(key)
    except AccessPaused as error:
        if action == "status":
            return {"configured": False, "problem": GUIDANCE}
        raise ValueError(str(error)) from None
    return {"configured": True, "ending": key[-4:]}
