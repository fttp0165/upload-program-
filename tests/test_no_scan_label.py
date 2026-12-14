"""T206(Benny 2026-12-14「病毒掃描跟標示 先拿掉」,Q-20261214-1603)。

🔴 資料與 API 照舊誠實(`scan_status` 仍是 `not_scanned`,見 test_upload.py),**畫面不顯示**。
這條掃所有模板:任何頁面重新出現「未掃描 / 掃毒 / scan_status」都會紅 ——
拿掉的東西最容易在下一次改版時被照抄回來。
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_模板不顯示掃毒狀態():
    hits = []
    for path in (ROOT / "app/templates").rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        # 只看會輸出到畫面的部分:去掉 Jinja 註解 {# … #}
        import re

        visible = re.sub(r"\{#.*?#\}", "", text, flags=re.DOTALL)
        for word in ("未掃描", "掃毒", "scan_status", "not_scanned"):
            if word in visible:
                hits.append(f"{path.relative_to(ROOT)}:{word}")
    assert not hits, hits
