"""實寄一封測試信,驗證 SMTP 設定(T187)。

用法(在服務容器裡,讀的是正式的環境變數):

    python -m app.mailcheck --to 收件信箱

🔴 為什麼需要這支工具:公司 relay 回 `250 Queued` **不代表送達** —— From 帶顯示名稱、
HELO 不是 FQDN 的信,伺服器照樣回 250,然後靜默丟棄。唯一的證明是**收件人真的收到**。
所以本工具寄完會明講「去收件匣確認」,而不是印一個綠勾讓人以為完成了。

⚠ 本工具**不看 `MAIL_ENABLED`**:要能在正式打開寄信之前先驗證設定。
收件地址由操作者在指令列提供,只印到操作者自己的終端機,不進服務 log。
"""

import argparse
import sys

from .config import Settings
from .mailer import config_problem, deliver


def run(settings: Settings, to: str) -> int:
    """寄一封測試信。回傳 exit code(0 = 伺服器收下;仍須去收件匣確認)。副作用:SMTP 連線。"""
    problem = config_problem(settings)
    if problem:
        print(f"❌ 設定有問題,沒有寄出:{problem}")
        return 2

    print(f"主機 {settings.smtp_host}:{settings.smtp_port} · HELO {settings.smtp_helo_name} · From {settings.mail_from}")
    refused = deliver(
        settings,
        to,
        "[upload-program] 寄信測試",
        "這是 upload-program 的寄信測試信。\n\n收到這封信,代表通知信可以正常送達。"
        "\n\n—— 本信由系統自動寄出,請勿直接回覆。",
    )
    if refused is None:
        print("❌ 寄送失敗(連線或伺服器錯誤;例外型別已寫入服務 log)")
        return 1
    if refused:
        print(f"❌ 伺服器拒收:{refused}")
        return 1
    print("✅ 伺服器已收下這封信。")
    print("⚠ 這不代表送達:請到收件匣(含垃圾郵件匣)確認真的收到,才算設定完成。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="寄一封測試信,驗證 SMTP 設定")
    parser.add_argument("--to", required=True, help="收件信箱")
    args = parser.parse_args()
    return run(Settings(), args.to)


if __name__ == "__main__":
    sys.exit(main())
