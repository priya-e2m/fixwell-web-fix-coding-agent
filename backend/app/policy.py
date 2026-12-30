import posixpath
import re


ALLOWED_TOOLS = {"search", "read_file", "edit_file", "create_file", "run_build", "run_tests", "ask_question", "finish"}
PROTECTED_PARTS = {".github", "node_modules", ".git"}
PROTECTED_NAMES = {"package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"}
TEST_PATH = re.compile(r"(^|/)(__tests__|tests?|specs?)(/|$)|\.(test|spec)\.[^.]+$", re.I)


def normalize_repo_path(value: str) -> str:
    if not value or "\\" in value or value.startswith("/") or re.match(r"^[a-zA-Z]:", value):
        raise ValueError("Use a relative repository path.")
    path = posixpath.normpath(value)
    parts = path.split("/")
    if path in {".", ".."} or any(part in {"..", ""} for part in parts):
        raise ValueError("Path traversal is not allowed.")
    return path


def safe_repo_path(value: str) -> str:
    path = normalize_repo_path(value)
    parts = path.split("/")
    if any(part in PROTECTED_PARTS for part in parts) or parts[-1] in PROTECTED_NAMES or TEST_PATH.search(path):
        raise ValueError("Agent policy blocks changes to tests, package manifests, lockfiles, and .github/.")
    return path


def is_protected_for_edit(path: str) -> bool:
    try:
        safe_repo_path(path)
        return False
    except ValueError:
        return True
