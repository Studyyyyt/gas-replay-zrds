# 中燃在线小程序接口复现 (gas-replay-zrds)

目标: 微信小程序「中燃在线」(appid `wx2082cbdc25b3b8e6`, 燃气缴费/充值) 的查询类接口
本地 Python 复现。**仅只读查询，不含任何下单/支付写接口。**

## 目录结构

```
gas-replay-zrds/
├── gas_replay.py              # 主脚本: 签名 + 查询接口复现
├── app.py                     # Docker 单容器入口: 调度采样/快照 + 只读 API
├── Dockerfile                 # 容器镜像 (不 COPY 业务代码)
├── docker-compose.yml         # 容器编排 (挂载/环境变量/健康检查)
├── requirements.txt           # 容器运行依赖
├── .env.example               # 部署配置模板 (复制为 .env)
├── GUIDE.md                   # ★ 新手部署说明书 (群晖 / GitHub 拉取)
├── DOCKER.md                  # Docker 部署速查
├── extract_network_events.py  # 从 WMPFDebugger 协议日志提取抓包事件
├── refresh_session.py         # 会话凭证刷新
├── import_session.py          # 从 cURL/HAR 导入会话
├── API_PROFILE.md             # ★ 接口特征档案 (签名体系/接口清单/字段映射/解包参数) — 分析中燃先看这个
├── api_profile.json           # ★ 同上的机器可读版
├── ANALYSIS.md                # 逆向分析报告 (签名算法/字段来源/抓包方法)
├── README.md                  # 本文件
├── captures/                  # 抓包结果 + session.json (已 gitignore, 不入库)
├── data/                      # 每日数据库 + 存档 + 快照 (已 gitignore)
├── tools/                     # wxapkg 解密+解包工具
│   ├── wxapkg_decrypt.py
│   └── wxapkg_unpack.py
└── miniprogram_src/           # 小程序解包源码 (app-service.js 业务逻辑)
```

## 依赖

```bash
pip3 install requests pycryptodome   # pycryptodome 仅解包 wxapkg 时需要
```

## gas_replay.py 使用

```bash
cd gas-replay-zrds
python3 gas_replay.py
```

直接运行默认流程:
1. `getBindGasCustList` — 拉绑定户列表
2. `findCustInfoByCustCodeAndCustName` — 查第一个户的客户信息 → **账户余额** (`newCountMoney`, 为空时 `countMoney+awardMoney-oweMoney`)
3. `queryLatestMeterInfo.do` (icCardCode=响应里的 cardNo) → **表内余额/表内气量** (`effeGas`)

自定义调用:

```python
from gas_replay import query_balance, get_bind_gas_cust_list, get_payment_log

custs = get_bind_gas_cust_list()            # 绑定户列表
bal = query_balance("5121542940", "*涛")    # 账户余额 + 表内余额 (同"去充值"页)
print(bal)

log = get_payment_log("5121542940", "20260101", "20261208")  # 缴费记录
```

### 全量快照 (JSON)

```bash
python3 gas_replay.py --json                          # 第一个户的完整快照
python3 gas_replay.py --account 5121542940 --json     # 指定户
python3 gas_replay.py --all-accounts --json           # 所有绑定户
python3 gas_replay.py --json --save data/archive      # 归档为 <户号>.json
```

快照包含余额、表计、阶梯、月度/逐次抄表用气、缴费、消息公告和派生分析指标，结构见 `DATA_COVERAGE.md`。
凭证路径可用环境变量覆盖（容器里常用）:

```bash
ZRDS_SESSION_FILE=/data/session.json python3 gas_replay.py --json
```

### 每日采样 (补昨日用量)

```bash
python3 gas_replay.py --sample                 # 采样一次, 写入 data/daily_samples.db
python3 gas_replay.py --all-accounts --sample  # 所有绑定户
python3 gas_replay.py --all-accounts --sample --save /tmp/archive   # 同时把完整快照存到目录
```

- 建议取 08:00 之后的时间；采样器会保留当天 08:00 后的第一份样本作为严格值
- 容器调度用的是 `--sample --save`：一次抓取同时更新每日表 + 完整快照落盘（不重复调接口）
- 快照自动带上 `usage.daily`、`analysis.yesterday_usage_m3`、`analysis.avg_daily_usage_7d_m3`
- 数据库默认 `data/daily_samples.db`，可用 `--db` 或 `ZRDS_DATA_DIR` 覆盖
- 多账户：表主键为 `(date, cust_code)`，同一天每个户各一行；旧库首次写入自动迁移，数据不丢

### effeGas 单位说明

页面模板按表类型切换标签: 金额型表显示「表内余额（元）」，气量型表显示「表内气量（方）」。
接口返回同一个字段 `effeGas`，单位由表具类型决定：

- 金额型表（如 cardType `5200`）: `effeGas` 单位为元，快照会折算 `remaining_gas_m3 = effeGas ÷ 当前阶梯价`
- 气量型表: `effeGas` 即方

`query_balance()` 保持原始值不换算；需要统一口径用 `--json` 快照。

## 凭证过期怎么办

`gas_replay.py` 优先读取 `captures/session.json`（由 `refresh_session.py` 维护）。
代码里不内置任何真实凭证；文件缺失时接口会提示「未取到绑定户」。

最快恢复（2 步）:

1. 微信里打开小程序「中燃在线」→ 进燃气服务页（会静默登录，无需点「一键登录」）
2. 刷新会话:

```bash
python3 refresh_session.py
```

常驻模式（打开小程序就自动更新，之后不用敲命令）:

```bash
python3 refresh_session.py --watch
```

原理: WMPFDebugger 协议日志里，登录后第一批业务请求就带着新的
`userId / accessToken / x-mas-app-info`；脚本取最新一组 → `checkMasInfo` 验证 → 写入
`captures/session.json`（权限 600）。同一端重新登录会轮换该端旧 token；不同端会话可并存（手机 session 实测存活 ≥5.65 天）。

### 手机 Reqable 抓包导入

手机端 Reqable 选中任意 `zrds.95007.com` 请求 → 复制为 cURL（或导出 HAR），三种传回方式:

```bash
# 1) 局域网直收（最快, 同一 Wi-Fi）: 电脑跑
python3 import_session.py --serve
# 手机浏览器打开终端打印的地址, 粘贴 cURL 提交

# 2) 微信文件传输助手: 手机发过去, 电脑上
python3 import_session.py          # 粘贴 cURL, Ctrl-D 结束

# 3) HAR 文件
python3 import_session.py --file capture.har
```

脚本会提取 `userId/accessToken/x-mas-app-info` → `checkMasInfo` 验证 → 写 `captures/session.json`。

手动兜底（脚本不可用时）:

```bash
# WMPFDebugger 开协议日志 (本机微信运行中、小程序已打开)
WMPF_PROTOCOL_DEBUG=1 node src/index.js > /tmp/wmpf_debug.log 2>&1 &
# 小程序里重进一次燃气服务页，然后提取事件
python3 extract_network_events.py /tmp/wmpf_debug.log
# 从 captures/gas_zrds_requests.json 复制新的 userId/accessToken/x-mas-app-info
# 到 captures/session.json（或 gas_replay.py 的回退 SESSION）
```

## 重新解包小程序源码 (可选)

```bash
PKG_DIR="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/users/<user-hash>/applet/packages/wx2082cbdc25b3b8e6/123"
python3 tools/wxapkg_decrypt.py "$PKG_DIR/__APP__.wxapkg" /tmp/__APP__.wxpkg
python3 tools/wxapkg_decrypt.py "$PKG_DIR/_pages-gas-service_.wxapkg" /tmp/_pages-gas-service_.wxpkg
python3 tools/wxapkg_unpack.py /tmp/__APP__.wxpkg miniprogram_src/
python3 tools/wxapkg_unpack.py /tmp/_pages-gas-service_.wxpkg miniprogram_src/
```

## Docker / 群晖部署

单容器：镜像内只有 Python + 依赖（不 COPY 业务代码），代码/数据/session 全部 bind mount；
容器内定时采样、每日快照，并对外提供只读 HTTP API 供其他服务集成。
新手从零部署看 `GUIDE.md`（步骤版说明书），速查看 `DOCKER.md`。

```bash
# 群晖上 (推荐从 GitHub 拉取)
git clone https://github.com/<你的账号>/<仓库名>.git gas-replay-zrds
cd gas-replay-zrds
cp .env.example .env      # 至少改 API_TOKEN
docker compose up -d --build

curl http://NAS_IP:8787/healthz
curl -H "Authorization: Bearer $API_TOKEN" "http://NAS_IP:8787/api/v1/summary?cust_code=5121542940"
```

- 挂载：`./:/app:ro`（代码）、`./data:/data`（DB+存档，读写）、`./captures:/session:ro`
  （**目录挂载**——`refresh_session.py` 原子替换 session.json，单文件挂载会永远读到旧 token）
- 采样点：`.env` 的 `SAMPLE_TIMES`（逗号分隔，如 `08:20,20:20`），每个点抓完整快照存
  `data/archive/<日期>/<HHMM>/<户号>.json`，同时更新每日表；API 直接读最新存档
- API（Bearer Token，只读 GET；另有 `POST /api/v1/sample` 手动触发一次采样，无下单/支付端点）：
  `/healthz`、`/api/v1/accounts`、`/api/v1/daily?cust_code=..&days=90`、
  `/api/v1/snapshots/latest?cust_code=..`、`/api/v1/summary?cust_code=..`、`POST /api/v1/sample`
- 更新：`git pull` 后 `gas_replay.py` 下一轮生效；`app.py`/`.env` 改动 `docker compose up -d`；
  依赖变化 `docker compose up -d --build`
- session 更新：覆盖 NAS 上的 `captures/session.json` 即可，无需重启
- **上 GitHub 前**：`.gitignore` 已排除 `captures/`（含登录凭证）、`data/`、`.env`、`*.tar.gz`；
  仓库建议设为私有

## 接口与签名速查

- 网关 `https://zrds.95007.com`，POST 表单
- `signature = md5(seed + "yph1234567890" + timeStamp)`，seed 优先级
  `autoSrvId > custCode > compcode > compCode > userId > mobile`（8/8 抓包样本验证通过）
- `queryLatestMeterInfo.do` 不签名；请求头 userId/accessToken/x-mas-app-info/accessFrom 必带
