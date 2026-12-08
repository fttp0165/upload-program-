"""T172:交給設計的頁面快照清單不得漏頁。

`tools/ui_snapshots/export_html.py` 的 `PAGES` 是「前端有哪些頁面」的清單,設計師拿到的
HTML / SVG 全部由它決定。新增一個頁面路由卻忘了加進清單,不會有任何錯誤訊息 ——
設計稿就這樣少了一頁。這條測試掃 `web.py` 與 `issues.py` 的 GET 頁面路由逐一比對。
"""

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 不是頁面的 GET:靜態檔、API(/v1/…)
NOT_PAGES = {"/static/{path:path}"}


def _get_routes(path: Path) -> set[str]:
    routes = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        # 只認 `router.get("…")`;一般的 `dict.get("accept")` 不是路由
        func = node.func if isinstance(node, ast.Call) else None
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and isinstance(func.value, ast.Name)
            and func.value.id == "router"
        ):
            if node.args and isinstance(node.args[0], ast.Constant):
                route = node.args[0].value
                if route not in NOT_PAGES and not route.startswith("/v1/"):
                    routes.add(route)
    return routes


def _manifest() -> set[str]:
    spec = importlib.util.spec_from_file_location(
        "export_html", ROOT / "tools" / "ui_snapshots" / "export_html.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass 需要模組已登記在 sys.modules
    spec.loader.exec_module(mod)
    return {page.route for page in mod.PAGES}


def test_每個頁面路由都在快照清單裡():
    pages = _get_routes(ROOT / "app" / "routers" / "web.py") | _get_routes(
        ROOT / "app" / "routers" / "issues.py"
    )
    missing = sorted(pages - _manifest())
    assert not missing, f"這些頁面沒有快照(請加進 tools/ui_snapshots/export_html.py 的 PAGES):{missing}"


def test_快照清單沒有不存在的路由():
    pages = _get_routes(ROOT / "app" / "routers" / "web.py") | _get_routes(
        ROOT / "app" / "routers" / "issues.py"
    )
    stale = sorted(_manifest() - pages - {"(錯誤頁)"})
    assert not stale, f"快照清單裡有已不存在的路由:{stale}"
