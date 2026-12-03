# ask-relay — タップで質問の受け口

デスクトップのアバターにタップして送った質問を受けて、その環境の Claude
（headless 実行）に短く答えさせ、文字で返す小さなサーバーです。

- `ask_server.py` — Python 標準ライブラリのみ。`POST /ask {"q": "..."}` に
  `{"a": "..."}` を返します。
- 環境変数: `ASK_HOST`（待ち受けるアドレス。**必ずプライベートネットワーク
  （Tailscale 等）のアドレスにすること**。公開すると誰でも質問できてしまいます）、
  `ASK_PORT`（既定 8931）、`ASK_CLAUDE`（claude バイナリのパス）。
- 常駐化は `avatar-ask.service.tmpl` を自分の環境に合わせて systemd に
  入れるか、好きな方法で `ask_server.py` を起動しっぱなしにしてください。
- PC 側は `app/config.json` の `ask_url` に `http://<このマシンのアドレス>:8931/ask`
  を設定します。
- 答えはアバター側で吹き出し表示のみ。読み上げはしません（仕様です）。
