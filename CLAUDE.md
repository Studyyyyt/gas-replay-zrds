# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目定位

微信小程序「中燃在线」(appid `wx2082cbdc25b3b8e6`) 只读查询接口的本地 Python 复现，附带中燃系 (95007/zrds) 小程序接口特征档案，供后续分析复用。

**红线：只复现只读查询接口。** 支付/下单写接口（`API_PROFILE.md` §4.3 列出的 `wxGasPayForMp` 等）只记录特征，不实现、不调用。

## 常用命令

```bash
pip3 install requests pycryptodome   # pycryptodome 仅 wxapkg 解包时需要

python3 gas_replay.py                # 默认流程: 绑定户列表 → 第一个户的账户余额 + 表内余额
python3 gas_replay.py --json         # 全量快照 (余额/表计/阶梯/用气/缴费/公告/派生分析)
python3 gas_replay.py --json --save data/archive   # 按时间归档为 <户号>.json
python3 gas_replay.py --all-accounts --json          # 所有绑定户
python3 gas_replay.py --sample                       # 每日采样, 写 data/daily_samples.db
```

凭证路径可用 `ZRDS_SESSION_FILE=/data/session.json` 覆盖；采样数据库可用 `ZRDS_DATA_DIR` 覆盖（容器挂载场景）。

Docker / 群晖（单容器，详见 `GUIDE.md` / `DOCKER.md`）：

```bash
cp .env.example .env                # 至少改 API_TOKEN
docker compose up -d --build        # 调度采样/快照 + 只读 API (:8787)
```

作为库调用（新增接口均已封装，`get_payment_log` 已实现）：

```python
from gas_replay import query_balance, get_bind_gas_cust_list, get_payment_log
custs = get_bind_gas_cust_list()
bal = query_balance("5121542940", "*涛")
log = get_payment_log("5121542940", "20260101", "20261208")
```

从 WMPFDebugger 协议日志提取抓包事件（输出到 `captures/`）：

```bash
python3 extract_network_events.py /tmp/wmpf_debug.log [输出目录]
```

token 失效后刷新会话（最快 2 步：微信打开小程序燃气页 → 跑一条命令）：

```bash
python3 refresh_session.py          # 提取最新 headers, checkMasInfo 验证, 写 captures/session.json
python3 refresh_session.py --watch  # 常驻监听, 打开小程序即自动更新
```

手机/其他电脑抓到的请求（Reqable cURL/HAR）导入会话：

```bash
python3 import_session.py [--file x.har]   # stdin 粘贴 cURL, 验证后写 session.json
python3 import_session.py --serve          # 局域网收件箱, 手机浏览器粘贴 cURL
```

wxapkg 解密 + 解包（包路径含用户 hash，完整路径见 README）：

```bash
python3 tools/wxapkg_decrypt.py "$PKG_DIR/__APP__.wxapkg" /tmp/__APP__.wxpkg
python3 tools/wxapkg_unpack.py /tmp/__APP__.wxpkg miniprogram_src/
```

## 重新抓包 / 更新登录态

会话凭证由 `refresh_session.py` 维护在 `captures/session.json`，`gas_replay.py` 启动时优先读取（读不到回退代码内 `_FALLBACK_SESSION`）。**同一端重新登录会轮换该端 masToken 并使其失效**；不同端会话可并存（实测手机 session 存活 ≥5.65 天，Mac 多次登录未影响）。接口 401 或业务码异常时按最快流程刷新：

1. 微信里打开小程序「中燃在线」→ 进燃气服务页（自动静默登录，不必点按钮）
2. `python3 refresh_session.py`（或常驻 `--watch`，之后打开小程序即自动更新）

原理: 登录后第一批业务请求带着新 `userId/accessToken/x-mas-app-info`，脚本从协议日志提取最新一组，`checkMasInfo` 验证后原子写入 session.json。登录 code 由微信客户端签发，本地不可伪造；手动兜底流程见 README。

## 数据流

WMPFDebugger 协议日志 → `extract_network_events.py` 提取并关联 → `captures/*.json` → `API_PROFILE.md` / `api_profile.json`（特征档案）→ `gas_replay.py`（签名 + 调用）。

## 核心架构

### 签名体系（`gas_replay.py` 的 `sign()`，逆向自主包 `L()` 函数）

- 主变体：`signature = md5(seed + "yph1234567890" + timeStamp)`，`timeStamp = Date.now()` 毫秒，两者追加为表单字段；`content-type` 为 `application/x-www-form-urlencoded`
- seed 优先取接口层显式指定字段，否则按回退链取第一个非空：`autoSrvId > custCode > compcode > compCode > userId > mobile`
- 不签名接口：`zrmgr_iot/*`、`tracking/*`、登录三件套（`/user/checkCodeLogin`、`/user/codeLogin`、`/pay/auth/jscode2session`），脚本里用 `post(..., signed=False)`
- 变体 D（`/wisdom/keyAccount|gasplan|auth/*`，JSON body + 请求头签名）：`signature = md5(encodeURIComponent(JSON.stringify(sortKeys(params))) + x-mas-app-info + timeStamp)`；响应 `flag=1` 时 `data` 用 AES-128-ECB key `40AE87E0B3D1E762` 解密。详见 `API_PROFILE.md` §3 变体 D
- 档案中还记录了未在脚本实现的两种变体：`yphsh1234567890` 盐（表具充值流程，参数名 `sign`）和 `/wisdom/gasinfo/*` 的 AES-128-ECB 加密（Pkcs7）

### 余额语义（勿擅自换算）

- 账户余额 = `findCustInfoByCustCodeAndCustName` 响应 `data.newCountMoney`；为空时兜底 `countMoney + awardMoney - oweMoney`
- 表内余额 = `queryLatestMeterInfo.do` 响应 `data.effeGas`；`icCardCode` 取 findCustInfo 响应的 `cardNo`
- `effeGas` 单位由表具类型决定：金额型表=元，气量型=方。页面按 `isMoneyMeter(cardType, subCardType)` 切换标签（模板源码约 2996 行）；`query_balance()` 保留原始值，`--json` 快照对金额表按当前阶梯价折算 `remaining_gas_m3`
- 响应信封：`{"status": "1"=成功, "message": ..., "data": 数组或对象}`

### 抓包关联的关键坑

- WeChatAppEx 无 `--remote-debugging-port`，CDP 只能经 WMPFDebugger（frida patch → 9421 → 62000 代理）
- 协议层无 session/target 路由：`Runtime.evaluate` 永远落在渲染层（page-frame.html，无 `wx`/`getApp`），AppService worker 不可达 → JS hook 方案不可行，只能走协议日志
- `requestId` 跨连接复用 (1.1/1.2...)，关联响应必须按 `requestTime` 顺序匹配（`extract_network_events.py` 的 `correlate()` 已处理）
- response body 默认不落盘，只有 DevTools 前端点开请求触发 `Network.getResponseBody` 才有

### wxapkg 解密格式 (V1MMWX)

`PBKDF2(appid, "saltiest", 1000 iter)` 派生 key → AES-256-CBC（IV `the iv: 16 bytes`）解前 1024B 取 1023B + 余量单字节 XOR。XOR key 由 `wxapkg_decrypt.py` 暴力推导（本 appid 实测 `0x65`）。解密后裸格式首字节 0xBE、索引表从偏移 0x12 开始（非标准头），所以两个工具都用贪婪扫描解析条目表，遇到第一条坏数据即停。

## Docker / 群晖部署（仓库根目录）

单容器：调度线程 + Waitress 只读 API。镜像（`python:3.12-slim` + `requests/flask/waitress`）不 COPY 业务代码，运行全靠 bind mount；Docker 文件（Dockerfile / docker-compose.yml / requirements.txt / app.py / `.env.example` / `.dockerignore`）都在仓库根目录：

- `./:/app:ro` — 仓库代码；`./data:/data` — 读写（DB + archive）；`./captures:/session:ro` — **必须是目录挂载**。`refresh_session.py` 用 rename 原子替换 session.json（inode 变化），挂单文件会永远读到旧 token
- `app.py`：主线程用 subprocess 调 `gas_replay.py`。每天按 `SAMPLE_TIMES`（逗号分隔 HH:MM，默认 08:20）逐点触发 `--all-accounts --sample --save <archive>/<日期>/<HHMM>`，一次抓取同时落盘完整快照（`<户号>.json`）+ 更新每日表（`last_sample_slot` 防同日重复；失败 10 分钟节流重试；启动补采已到点未采的槽）。API 读 archive 里每户最新一份，不再有独立的每日快照任务；另有 `POST /api/v1/sample` 供面板手动重抓（10 秒节流 + 单任务锁）。若本次表计接口没返回读数/余额，会用上一份完整存档的 `meter` 块补齐，避免面板被清空。心跳最多 5 分钟落盘一次。后台线程 Waitress(8 threads)。改 `gas_replay.py` 下一轮子进程生效，改 `app.py` 需 `docker compose restart`，改依赖才 rebuild
- API 契约：`/healthz` 无鉴权；其余 `/api/v1/{accounts,daily,snapshots/latest,summary}` 需要 `Authorization: Bearer $API_TOKEN`，token 为空时全部 503。只读 GET；另有 `POST /api/v1/sample` 手动触发一次采样（同样 Bearer，10 秒节流，同一时间只允许一个抓取任务），仍然没有下单/支付端点
- 数据层：`daily_samples` 复合主键 `(date, cust_code)`，旧库首次写入时自动迁移；写连接 WAL + busy_timeout，API 读连接 `PRAGMA query_only=ON`；快照 tmp→600→`os.replace` 原子落盘
- `app.py` 保持 Python 3.9 语法兼容（不用 `X | None`、match），方便本机直接跑
- 上 GitHub：`captures/`（含凭证）、`data/`、`.env`、`*.tar.gz` 已在 `.gitignore`；`gas_replay.py` 不再内置真实凭证（`_FALLBACK_SESSION` 为空占位）

## 文档优先级

- `API_PROFILE.md` / `api_profile.json` — 接口特征单一事实源：签名变体、接口清单（seed 列）、字段映射、环境特征、噪声域名。分析中燃系新目标先读这个
- `ANALYSIS.md` — 签名算法与余额字段的逆向推导过程、实测数据
- `DATA_COVERAGE.md` — 14 项家庭能源面板指标的数据覆盖方案（接口→指标映射、口径约定、后续计划），可直接用于展示
- `miniprogram_src/app-service.js` — 主包业务代码；API 请求层集中在约 9531 行，`L()` 签名函数约 9612 行，AES 加密约 9633 行
- `miniprogram_src/pages-gas-service/app-service.js` — 燃气页分包逻辑，余额展示模板约 2996 行
- `captures/` — 已抓取的请求样本（`gas_zrds_requests.json` 为业务请求，`network_events_raw.json` 为全量 Network 事件）

## 其他注意事项

- 仓库无测试框架；验证方式是运行 `gas_replay.py` 对真实接口取数（凭证有效时返回 200 真实数据）
- 修改 `gas_replay.py` 时保持现有函数签名（`get_bind_gas_cust_list` / `find_cust_info` / `query_balance` / `query_latest_meter` / `post` / `sign`）可 import 复用
- `/tmp/wmpf_debug.log` 可能非常大（GB 级，含 hex dump），`extract_network_events.py` 按行流式读取
