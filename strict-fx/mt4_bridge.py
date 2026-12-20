"""The published alert profiles cannot route MT4 commands."""


def normalize_symbol(sym):
    return str(sym).strip().upper().replace(".V", "").replace("/", "")


def is_configured():
    return False


def execute_open(*args, **kwargs):
    raise RuntimeError("Order execution is disabled")


def execute_close(*args, **kwargs):
    raise RuntimeError("Order execution is disabled")


def get_dashboard_text():
    return "Read-only scanner"
