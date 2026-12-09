# 群晖 Docker 部署 + 每日数据 API

> 新手从零开始？先看图文步骤版：[`GUIDE.md`](GUIDE.md)；本文件是速查版。

单容器：调度线程定时采样/快照（subprocess 调 `gas_replay.py`，卡住不拖死 API），
Waitress 后台线程提供只读 HTTP API。镜像内只有 Python + 依赖，**业务代码全部 bind mount**。

## 目录要求

完整仓库放在群晖（推荐直接从 GitHub `git clone`），例如：

```
/volume1/docker/gas-replay-zrds/
├── app.py / gas_replay.py ...   # 业务代码 + 容器入口
├── Dockerfile / docker-compose.yml / requirements.txt
├── captures/                    # 必须包含 session.json (目录只读挂载; 不进 git)
└── data/                        # 持久化: daily_samples.db + archive/ + snapshots/ (不进 git)
```

compose 用的是 `./` 相对路径，在仓库根目录操作，别把文件拆开。

## 首次部署

```bash
mkdir -p /volume1/docker && cd /volume1/docker
git clone https://github.com/<你的账号>/<仓库名>.git gas-replay-zrds
cd gas-replay-zrds
cp .env.example .env
# 编辑 .env, 至少改 API_TOKEN (建议: openssl rand -hex 24)
docker compose up -d --build    # 群晖访问不了 Docker Hub 时: 先 docker load 离线包, 再去掉 --build
docker compose ps               # STATUS 应为 healthy (约 30s 后)
docker compose logs -f --tail=50
```

> `captures/session.json` 不在仓库里，需按 GUIDE 的方法生成后单独传到 NAS。

启动时若今天已有到点的采样点且还没采过，会立即补采一次；若 `data/snapshots/` 为空会补一次完整快照。
之后每天在每个 `SAMPLE_TIMES` 时间点抓取一次（完整快照存 `data/archive/<日期>/<HHMM>/`，同时更新每日表），
每天 `SNAPSHOT_TIME`（默认 08:10）后生成一次 API 用的最新快照。

## 环境变量（.env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `TZ` | Asia/Shanghai | 容器时区 |
| `API_PORT` | 8787 | 宿主与容器端口 |
| `API_TOKEN` | (空) | Bearer 鉴权；**为空时 `/api/*` 全部 503**（health 仍可用） |
| `SAMPLE_TIMES` | 08:20 | 每天固定采样点，逗号分隔（如 `08:20,20:20`）。每个点抓完整快照存 `data/archive/<日期>/<HHMM>/` 并更新每日表；**建议至少一个取 08:00 之后**，否则昨日用量算不出来 |
| `SNAPSHOT_TIME` | 08:10 | 每日 API 用完整快照时间 (HH:MM)，一天一次 |
| `HISTORY_MONTHS` | 12 | 快照的用气历史窗口（月） |

改完 `.env` 需 `docker compose up -d` 重建容器才生效（`restart` 不会应用新环境变量）；
`gas_replay.py` 的业务代码改动则下一轮采样自动生效，无需重启。

## API

`Authorization: Bearer $API_TOKEN`（`/healthz` 除外）。只读 GET，无任何写接口。

| Method | Path | Params | 返回 |
|---|---|---|---|
| GET | `/healthz` | — | `status/time/db/snapshots/heartbeat_age_s/session_present` |
| GET | `/api/v1/accounts` | — | 账户列表（DB + 快照合并） |
| GET | `/api/v1/daily` | `cust_code` 必填, `days` 1..3650 (默认 90) | 每日采样: `daily[]`、`yesterday_usage_m3`、`yesterday_usage_confidence`、`avg_daily_usage_7d_m3` |
| GET | `/api/v1/snapshots/latest` | `cust_code` 必填 | 最新快照 JSON 原文（`X-Snapshot-File` 头给出文件名） |
| GET | `/api/v1/summary` | `cust_code` 必填 | 扁平化集成字段（见下） |

错误码：`400 invalid_cust_code/invalid_days`、`401 unauthorized`、
`404 account_not_found/snapshot_not_found`、`503 api_token_not_configured`。

`/summary` 关键字段：`account_balance_cny`、`arrears_cny`、`meter_balance_value/unit`、
`remaining_gas_m3`、`tier_price_cny_per_m3`、`tier_remaining_m3`、`year_usage_m3`、
`last_month_usage_m3`、`meter_reading_m3`、`reading_lag_days`、`unbilled_usage_m3`、
`yesterday_usage_m3`、`avg_daily_usage_7d_m3`、`payment_last_cny`、`payment_month_cny`、
`low_balance`、`snapshot_generated_at`。

```bash
TOKEN=$(grep ^API_TOKEN .env | cut -d= -f2)
HOST=http://NAS_IP:8787

curl -s $HOST/healthz
curl -s -H "Authorization: Bearer $TOKEN" "$HOST/api/v1/accounts"
curl -s -H "Authorization: Bearer $TOKEN" "$HOST/api/v1/daily?cust_code=5121542940&days=90"
curl -s -H "Authorization: Bearer $TOKEN" "$HOST/api/v1/summary?cust_code=5121542940"
```

## 更新会话 token（不用重启）

`refresh_session.py` 用 rename 原子替换 `session.json`，所以这里挂的是 **captures 目录**
（单文件挂载会钉死旧 inode，容器永远读旧 token）。NAS 上更新：

1. 微信打开「中燃在线」→ 进燃气服务页（静默登录）
2. Mac 上 `python3 refresh_session.py`，或手机 Reqable 抓 cURL 后 `python3 import_session.py`
3. 把新的 `captures/session.json` 覆盖到 NAS：`/volume1/docker/gas-replay-zrds/captures/session.json`（权限 600）
4. 下一轮采样自动生效，**无需重启容器**

或直接 `docker compose exec gas-zrds ls -l /session/` 确认容器内可见。
`/healthz` 的 `session_present` 可快速确认文件存在。

## 更新代码

GitHub 流程：本地 push 后，群晖上 `git pull`，再按下面处理：

| 改动 | 操作 |
|---|---|
| `gas_replay.py` / 其他业务代码 | `git pull` 后下一轮任务（下一个采样点或手动触发）自动生效，**不用重启** |
| `app.py` | `git pull && docker compose up -d`（重建容器） |
| `requirements.txt` / Dockerfile | `docker compose up -d --build` |

验证镜像里没有业务代码：`docker run --rm --entrypoint ls gas-zrds:local /app` 应为空/仅默认内容。

## 数据与备份

- `data/daily_samples.db`：每日采样表（复合主键 `date+cust_code`，每天每户一行；WAL 模式，API 并发读不阻塞）
- `data/archive/<日期>/<HHMM>/snapshot_<户号>_<时间戳>.json`：每个采样点的完整快照存档（原子写 + 600 权限）
- `data/snapshots/snapshot_<户号>_<时间戳>.json`：API 用的最新每日快照（每天一次）
- `data/.state/`：心跳、当天已采过的采样点标记、当天快照标记（删掉标记会触发重采/重拍）
- 备份：停容器后打包 `data/` 即可；或热备 `sqlite3 data/daily_samples.db ".backup /tmp/copy.db"`
- 存档/快照不自动清理，按平时用量自行保留或压缩（单份约 20KB）

## 安全注意

- 仅限局域网使用，**不要把端口映射到公网**；需要外网访问请自行加反代 + TLS + 更强鉴权
- 容器默认 root，NAS 上的 DB/快照为 root:600；查看需要 `sudo` 或走 API
- 本项目只做只读查询，API 不提供下单/支付端点
- 上 GitHub 前确认 `.gitignore` 生效：`captures/`（含 accessToken）、`data/`、`.env`、
  `*.tar.gz` 都不入库；仓库建议设为私有

## 常见问题

| 现象 | 处理 |
|---|---|
| `/api/*` 返回 503 | `.env` 里 `API_TOKEN` 为空；填好后 `docker compose up -d` |
| `/healthz` 为 degraded | 还没有样本/快照；看 `docker compose logs` 是否采样失败（多为 token 过期，按上节更新 session） |
| 采样日志提示"获取不到用户id" | 会话失效；更新 `captures/session.json` |
| 容器健康检查失败 | `docker compose logs` 看 app.py 启动错误；确认 `.env`/端口占用 |
| 时间不对 | 确认 `TZ=Asia/Shanghai`；快照时间按容器本地时区判断 |
| 改了 `gas_replay.py` 没变化 | 等下一轮采样；或 `docker compose exec gas-zrds python3 /app/gas_replay.py --all-accounts --sample` 手动跑一次 |
