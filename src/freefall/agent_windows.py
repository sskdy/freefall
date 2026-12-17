"""Native Windows CLI discovery. Do not launch shell or npm shims."""
from pathlib import Path


def safe_owner(path):
    import win32api
    import win32security as security
    import ntsecuritycon as rights

    try:
        token = security.OpenProcessToken(win32api.GetCurrentProcess(), rights.TOKEN_QUERY)
        sid = security.GetTokenInformation(token, security.TokenUser)[0]
        trusted = {security.ConvertSidToStringSid(sid), "S-1-5-18", "S-1-5-32-544"}
        info = security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
                                             security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
        acl = info.GetSecurityDescriptorDacl()
        if acl is None or security.ConvertSidToStringSid(info.GetSecurityDescriptorOwner()) not in trusted:
            return False
        write = (rights.FILE_WRITE_DATA | rights.FILE_APPEND_DATA | rights.FILE_DELETE_CHILD |
                 rights.DELETE | rights.WRITE_DAC | rights.WRITE_OWNER | rights.GENERIC_WRITE | rights.GENERIC_ALL)
        for n in range(acl.GetAceCount()):
            (kind, flags), mask, *fields = acl.GetAce(n)
            if flags & security.INHERIT_ONLY_ACE or kind == security.ACCESS_DENIED_ACE_TYPE:
                continue
            if mask & write and security.ConvertSidToStringSid(fields[-1]) not in trusted:
                return False
        return True
    except (win32api.error, OSError, ValueError, TypeError):
        return False


def find(binary, env, home):
    from .providers.chatgpt import trusted_executable, _path_dirs

    exe = binary + ".exe"
    candidates = [home / ".local" / "bin" / exe]
    if env.get("APPDATA"):
        npm = Path(env["APPDATA"]) / "npm" / "node_modules"
        packages = {
            "codex": "@openai/codex/node_modules/@openai/codex-win32-*/vendor/*/bin",
            "claude": "@anthropic-ai/claude-code/bin",
        }
        if binary in packages and npm.is_absolute():
            candidates.extend(npm.glob(packages[binary] + "/" + exe))
    candidates.extend(Path(folder) / exe for folder in _path_dirs(env))
    return next((found for path in candidates if (found := trusted_executable(path))), None)
