"""Per-account Cloudflare API tokens in Windows Credential Manager."""

import ctypes as ct
from ctypes import wintypes as win
import os


class _Credential(ct.Structure):
    _fields_ = [
        ("Flags", win.DWORD), ("Type", win.DWORD), ("TargetName", win.LPWSTR),
        ("Comment", win.LPWSTR), ("LastWritten", win.FILETIME), ("CredentialBlobSize", win.DWORD),
        ("CredentialBlob", ct.c_void_p), ("Persist", win.DWORD), ("AttributeCount", win.DWORD),
        ("Attributes", ct.c_void_p), ("TargetAlias", win.LPWSTR), ("UserName", win.LPWSTR),
    ]


_GENERIC = 1
_LOCAL_MACHINE = 2  # Persist across this user's local logon sessions, without roaming.
_NOT_FOUND = 1168
if os.name == "nt":
    _creds = ct.WinDLL("advapi32", use_last_error=True)
    _creds.CredReadW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, ct.POINTER(ct.POINTER(_Credential))]
    _creds.CredReadW.restype = win.BOOL
    _creds.CredWriteW.argtypes = [ct.POINTER(_Credential), win.DWORD]
    _creds.CredWriteW.restype = win.BOOL
    _creds.CredFree.argtypes = [ct.c_void_p]
    _creds.CredFree.restype = None


def _target(account):
    return "EngineKang.BlogAssistant/Cloudflare/" + account


def read_token(account):
    if os.name != "nt":
        return os.environ.get("BLOG_CF_API_TOKEN", "")
    record = ct.POINTER(_Credential)()
    if not _creds.CredReadW(_target(account), _GENERIC, 0, ct.byref(record)):
        if ct.get_last_error() == _NOT_FOUND:
            return ""
        raise OSError("无法读取 Windows 凭据管理器。")
    try:
        blob = record.contents
        return ct.string_at(blob.CredentialBlob, blob.CredentialBlobSize).decode("utf-16-le")
    finally:
        _creds.CredFree(record)


def save_token(account, token):
    if os.name != "nt":
        raise OSError("当前系统需要通过 BLOG_CF_API_TOKEN 环境变量配置令牌。")
    raw = token.encode("utf-16-le")
    buffer = ct.create_string_buffer(raw)
    record = _Credential(Type=_GENERIC, TargetName=_target(account), UserName="Account Analytics Read",
                         CredentialBlobSize=len(raw), CredentialBlob=ct.addressof(buffer),
                         Persist=_LOCAL_MACHINE)
    if not _creds.CredWriteW(ct.byref(record), 0):
        raise OSError("无法写入 Windows 凭据管理器。")
