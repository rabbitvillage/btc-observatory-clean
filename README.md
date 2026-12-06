# btc-observatory

A **recording-only** observatory for Polymarket's 5-minute BTC Up/Down binary markets.
It collects public market data (order books, the 60-second TWAP reference stream and a
spot price), stores every snapshot in SQLite, and serves a small loopback-only web
dashboard for replaying price, depth and "how many shares could a virtual budget buy"
curves over time.

There is **no trading code**: no account, wallet, order placement or model prediction.

> Status: the original deployment has been retired. This repository is a sanitized
> public copy of the source code.

## Architecture

| File | Role |
|---|---|
| `server.py` | Loopback HTTP server: dashboard, JSON/CSV APIs, authenticated webhook (`POST /api/webhook`) |
| `collector.py` | Built-in collector for public endpoints (Polymarket Gamma/CLOB, live TWAP WebSocket, Coinbase spot); pushes into the same webhook |
| `market.py` | Validation / normalization of markets and books, budget capacity and fee estimates |
| `storage.py` | SQLite (WAL) persistence, size limits, persistent market-count limit |
| `static/` | Dashboard front-end (vanilla JS + canvas) |
| `deploy/btc-observatory.service` | Example hardened systemd unit |
| `tests/test_recorder.py` | Unit / integration tests (stdlib `unittest`) |

## Install

```bash
python3 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
```

## Configuration

No secrets or environment variables are required. Everything is a CLI flag:

| Flag | Description |
|---|---|
| `--data <DIR>` | Data directory (SQLite DB + auto-generated webhook bearer token, mode 0600). Required. |
| `--port <PORT>` | Loopback HTTP port (default in `server.py`). |
| `--market-limit <N>` | Stop recording after N markets (default 72). |
| `--no-collector` | Disable the built-in collector (webhook only). |

See `.env.example` for the same notes. The webhook token is created on first start inside
`--data`; never commit it.

## Run

```bash
python server.py --data ./data --port 8795
# open http://127.0.0.1:8795/ (loopback only; use an SSH tunnel to view remotely)
```

Tests:

```bash
python -m unittest discover -s tests -v
```

APIs and the webhook contract are documented (in Traditional Chinese) in
`Docs/推送介面與維護.md` and `Docs/custom-queries/觀測資料查詢.md`.

## License

MIT — see [LICENSE](LICENSE).

---

## 繁體中文說明

btc-observatory『比特幣五分鐘行情觀測站』只做記錄，不做交易。它採集 Polymarket 比特幣五分鐘漲跌盤的公開掛單、六十秒平均參考價與現貨價格，存入 SQLite，並提供只監聽本機的網頁介面，回放價格、深度與「虛擬預算可買份數」曲線。

- 沒有帳戶、錢包、下單或模型預測功能，輸出都不是下單指示。
- 不需要任何秘密或環境變數；推送驗證憑證首次啟動時自動產生在資料目錄。
- 安裝與執行方式見上方英文段落；介面與推送格式見 `Docs/`。
- 原部署已退役，本 repo 為去敏後的公開版原始碼。授權：MIT。
