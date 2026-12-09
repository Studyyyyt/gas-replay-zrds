# 中燃数据容器 · 新手说明书

> 适用环境: 群晖 DSM 7.2 (x86_64) · 只读采集容器 + HTTP API
> 配套文档: `DOCKER.md`（部署速查）· `DATA_COVERAGE.md`（指标口径）· `README.md`（抓包/会话细节）

---

## 0. 一句话说明

在群晖上跑一个 Docker 容器：它每天在设定的时间点（默认 08:20，可配多个）用你的
「中燃在线」账号抓取燃气数据，按日期/时间点存档，并通过只读 HTTP API 交给你的看板 / Home Assistant。
**它只查数据，不充值、不下单、不支付。**

---

## 1. 这个容器能做什么

| 功能 | 说明 | 结果在哪里看 |
|---|---|---|
| 定时采样 | 每天在 `SAMPLE_TIMES`（可多个，如 `08:20,20:20`）各抓一次完整快照，按时间存档并更新每日表 | `data/archive/<日期>/<HHMM>/` + `data/daily_samples.db` |
| 每日快照 | 每天 `SNAPSHOT_TIME`（默认 08:10）后生成一次 API 用的完整快照，一天一次 | `data/snapshots/*.json` |
| 启动补采 | 启动时若今天已有到点的采样点且未采过，立即补采一次；没有快照时自动补一份 | 日志 + 数据目录 |
| 只读 API | 5 个 GET 接口，JSON 输出，Bearer Token 鉴权 | 浏览器/curl 直接访问 |
| 多账户 | 一个账号下绑定的多个户，数据分开存放、分开查询 | `/api/v1/accounts` |
| 凭证热更新 | 换 `session.json` 不需要重启容器，下一轮采样自动生效 | — |
| 代码热更新 | 改 `gas_replay.py` 不用重建镜像，下一轮采样自动生效 | — |
| 健康检查 | 心跳、数据库行数、快照数量、会话是否存在 | `/healthz` |

容器内同时跑两件事：一个后台线程在定时抓数据，另一个线程在提供 API。
抓数据是独立子进程，网络卡住也不会拖死 API。

---

## 2. 工作原理（先懂三个词）

- **镜像**：装好 Python 和依赖的"系统盘"，不含业务代码，也不含你的数据。
- **容器**：镜像跑起来后的一个进程实例。
- **挂载（bind mount）**：把群晖上的文件夹"插"进容器里。容器读写的永远是群晖上的真实文件。

```
群晖 /volume1/docker/gas-replay-zrds/
├── app.py, gas_replay.py 等代码 → 只读挂进容器 /app      (改代码不用重建镜像)
├── captures/                    → 只读挂进容器 /session   (session.json 放这里)
├── data/                        → 读写挂进容器 /data      (数据库 + 存档 + 快照)
├── docker-compose.yml           → 容器编排 (镜像/挂载/环境变量)
├── Dockerfile / requirements.txt→ 构建镜像用
└── GUIDE.md / DOCKER.md         → 本说明书 / 部署速查
```

容器启动后：

```
每天 08:20 / 20:20:  抓完整快照 → data/archive/<日期>/<HHMM>/ + data/daily_samples.db
每天 08:10:          抓完整快照 → data/snapshots/       (给 API 用的最新一份)
任意时刻:            GET /api/v1/...                     → 从数据库和快照读数据返回 JSON
```

---

## 3. 准备工作

需要准备两样东西：

1. **代码仓库**：推荐推到 GitHub（建议**私有仓库**），群晖用 `git clone` 拉下来，
   以后更新一条 `git pull` 搞定；没有 GitHub 也可以把本地仓库打包上传。
2. **会话文件**：`captures/session.json`，里面是你的登录凭证
   （userId / accessToken / x-mas-app-info），**不在仓库里**，需要单独传到 NAS。
   获取方法见第 4 步。

镜像按需准备（二选一）：

- 群晖能访问 Docker Hub：不用准备，启动时 `docker compose up -d --build` 现场构建
- 群晖访问不了 Docker Hub：把本地导出的 `gas-zrds-amd64.tar.gz`（约 44MB）
  单独传到仓库根目录，用 `docker load` 加载（它被 `.gitignore` 排除，不走 GitHub）

群晖侧要求：

- DSM 7.2 及以上，安装「Container Manager」套件（Package Center 里搜）
- 在「控制面板 → 终端机和 SNMP」中勾选「启用 SSH 服务」
- 知道群晖的局域网 IP（例如 `192.168.1.10`）

> 镜像架构说明：本包是 `linux/amd64`，对应 x86 群晖。苹果 M 系列电脑本机构建出来的
> 是 arm64 镜像，不能放到 x86 群晖上跑（会报 `exec format error`）。

---

## 4. 获取会话文件（在 Mac 上做一次）

容器的抓数依赖微信小程序的登录态。登录凭证只能从真实微信请求里抓，本地无法伪造。
两种方法，任选其一：

### 方法 A：手机 Reqable 抓一个请求（推荐给新手）

1. 手机安装 Reqable（或 Stream 等抓包工具），按它的文档装好证书、开启 HTTPS 抓包。
2. 手机微信打开「中燃在线」→ 进燃气服务页（会静默登录）。
3. 在 Reqable 里找到任意一个 `zrds.95007.com` 的请求 → 复制为 **cURL**。
4. 把 cURL 发到电脑（微信文件传输助手即可），在仓库目录执行：

   ```bash
   cd gas-replay-zrds
   python3 import_session.py        # 粘贴 cURL，按 Ctrl-D 结束
   ```

   看到 `验证通过并已写入 session.json` 就成功了。

### 方法 B：Mac 微信 + WMPFDebugger 协议日志

适合已经按仓库根 `README.md` 配好 WMPFDebugger 的电脑：

```bash
# 1) 开协议日志（保持运行）
WMPF_PROTOCOL_DEBUG=1 node src/index.js > /tmp/wmpf_debug.log 2>&1 &

# 2) 微信打开小程序「中燃在线」→ 进燃气服务页

# 3) 提取最新凭证并验证
python3 refresh_session.py
```

看到 `[+] session 已更新` 即成功。文件在 `captures/session.json`（权限 600）。

### 会话会过期吗？

会。同一端重新登录会让旧 token 立即失效；不同设备的登录互不影响。
容器日志出现「获取不到绑定户」「status=2」时，就是 token 过期了，
按上面任一方法重新生成 `captures/session.json`，覆盖到群晖上即可，**不用重启容器**（见第 8 节）。

---

## 5. 部署到群晖（8 步）

### 第 1 步：把代码放到群晖

**方式 A（推荐，更新方便）**：先在电脑上把仓库推到 GitHub（建议私有），然后 SSH 里：

```bash
mkdir -p /volume1/docker
cd /volume1/docker
git clone https://github.com/<你的账号>/<仓库名>.git gas-replay-zrds
```

> 首次上传 GitHub（在电脑的仓库目录执行，提交前先看 `git status`）：
>
> ```bash
> git init
> git add .
> git status        # 确认没有 captures/session.json、data/、.env、*.tar.gz
> git commit -m "init"
> git branch -M main
> git remote add origin https://github.com/<你的账号>/<仓库名>.git
> git push -u origin main
> ```

**方式 B（不用 GitHub）**：File Station 在共享文件夹 `docker` 下建
`gas-replay-zrds`，把整个仓库压缩成 zip 拖进去解压。目录结构保持原样，
最终路径都是：

```
/volume1/docker/gas-replay-zrds
```

> `.gitignore` 已排除 `captures/`（登录凭证）、`data/`、`.env`、`*.tar.gz`：
> 从 GitHub 克隆下来的只有代码，凭证和数据不在里面，下一步单独放。

### 第 2 步：镜像（二选一）

- **群晖能访问 Docker Hub**：跳过本步和第 4 步，直接看第 5、6 步，启动时用 `--build`
- **访问不了**：把 Mac 上导出的 `gas-zrds-amd64.tar.gz` 单独传到：

```
/volume1/docker/gas-replay-zrds/gas-zrds-amd64.tar.gz
```

（这个包不在 GitHub 里，需要手动传一次；也可以用 GitHub Release 挂附件再下载。）

### 第 3 步：SSH 登录群晖

```bash
ssh 你的群晖用户名@群晖IP
sudo -i          # Docker 命令需要 root 权限
```

### 第 4 步：加载镜像

```bash
docker load -i /volume1/docker/gas-replay-zrds/gas-zrds-amd64.tar.gz
```

期望输出结尾有 `Loaded image: gas-zrds:local`。

### 第 5 步：准备配置文件

```bash
cd /volume1/docker/gas-replay-zrds
cp .env.example .env
```

编辑 `.env`（File Station 的文本编辑器或 `vi` 都行），至少改一项：

```ini
API_TOKEN=换成一段长随机字符串
```

生成随机 token 的方法（二选一）：

```bash
openssl rand -hex 24        # 在 SSH 里执行
```

`API_TOKEN` 就是以后访问 API 的密码，留空的话 API 会全部返回 503。

### 第 6 步：启动

```bash
cd /volume1/docker/gas-replay-zrds
docker compose up -d            # 已经 docker load 过镜像
# 或者：没有加载镜像、群晖能访问 Docker Hub 时
# docker compose up -d --build
```

> 加载过镜像就不要加 `--build`，`up -d` 会直接使用本地镜像。
> 如果这条命令报 `docker compose: command not found`，说明 DSM 版本太老（见第 11 节）。

### 第 7 步：检查状态

```bash
docker compose ps
```

等 30 秒左右，STATUS 应显示 `(healthy)`。

```bash
docker compose logs --tail=30
```

期望看到：

```
API 启动: 0.0.0.0:8787 (token 已配置)
调度启动: 每日采样点=08:20 快照时间=08:10 存档目录=/data/archive
[sample] [kept] 2026-12-09 reading=1537.53 m3 ...
[+] 快照已保存: /data/archive/2026-12-09/0820/snapshot_5121542940_....json
```

> 如果启动时还没到当天第一个采样点（默认 08:20），`[sample]` 这行暂时不会出现，属正常；
> 到点会自动执行，也可以手动触发一次（见第 8 节命令）。

### 第 8 步：从局域网访问

在任意一台同一局域网的电脑上：

```bash
curl http://群晖IP:8787/healthz
```

返回类似：

```json
{
  "status": "ok",
  "db": {"ok": true, "rows": 2, "last_sample_at": "..."},
  "snapshots": {"ok": true, "count": 2, "latest_at": "..."},
  "heartbeat_age_s": 12.3,
  "session_present": true
}
```

看到 `"status": "ok"` 就部署成功了。

---

## 6. 验证部署成功清单

- [ ] `docker compose ps` 显示 `healthy`
- [ ] `curl http://群晖IP:8787/healthz` 返回 `"status": "ok"`
- [ ] `healthz` 里 `session_present` 为 `true`
- [ ] `docker compose logs` 里有 `[kept]` 或 `[inserted]` 采样记录，且接口返回 `[200]`
      （若启动时尚未到当天第一个采样点，等到了会自动出现）
- [ ] 用带 token 的请求能拉到账户列表（见第 7 节第一个示例）
- [ ] 群晖 `data/` 目录里出现 `daily_samples.db`；第一次采样后 `data/archive/<日期>/<HHMM>/` 里有快照；`data/snapshots/` 有每日快照

---

## 7. API 使用手册

### 鉴权

除 `/healthz` 外，所有接口都需要请求头：

```
Authorization: Bearer <你的 API_TOKEN>
```

所有接口都是 **GET**，只读。返回 JSON，`Cache-Control: no-store`。

### 端点总览

| Method | 路径 | 参数 | 用途 |
|---|---|---|---|
| GET | `/healthz` | — | 探活（无需 token） |
| GET | `/api/v1/accounts` | — | 账户列表（户号、姓名、地址） |
| GET | `/api/v1/daily` | `cust_code`（必填）, `days`（1-3650，默认 90） | 每日采样历史 |
| GET | `/api/v1/snapshots/latest` | `cust_code`（必填） | 最新完整快照（原始 JSON） |
| GET | `/api/v1/summary` | `cust_code`（必填） | 扁平化指标（最常用） |

`cust_code` 就是户号。不知道户号？先查账户列表。

### 示例（把 `NAS_IP` 和 `TOKEN` 换成实际值）

**1）看有哪些户**

```bash
curl -H "Authorization: Bearer $TOKEN" "http://NAS_IP:8787/api/v1/accounts"
```

```json
{
  "generated_at": "2026-12-09T16:00:00+08:00",
  "accounts": [
    {
      "cust_code": "5121542940",
      "cust_name": "*涛",
      "address": "……",
      "org_code": "204747",
      "latest_sample_date": "2026-12-09",
      "latest_snapshot_at": "2026-12-09T15:56:10+08:00",
      "snapshot_file": "snapshot_5121542940_20261209T155613.json"
    }
  ]
}
```

**2）看某户最新汇总（面板最常用）**

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://NAS_IP:8787/api/v1/summary?cust_code=5121542940"
```

返回字段：

| 字段 | 含义 |
|---|---|
| `account_balance_cny` | 账户余额（元） |
| `arrears_cny` | 欠费（元） |
| `meter_balance_value` / `meter_balance_unit` | 表内余量原始值及单位（`cny` 元 / `m3` 方） |
| `remaining_gas_m3` | 剩余气量（方，金额表按当前阶梯价折算） |
| `tier_price_cny_per_m3` | 当前阶梯单价（元/方） |
| `tier_remaining_m3` | 距下一档还剩多少方 |
| `year_usage_m3` | 今年计费累计用气（方） |
| `last_month_usage_m3` | 上月抄表用气（方） |
| `meter_reading_m3` | 表计累计读数（方） |
| `reading_at` / `reading_lag_days` | 读数时间 / 滞后天数 |
| `unbilled_usage_m3` | 上次抄表以来未结算用气（方） |
| `yesterday_usage_m3` | 昨日用气（依赖本地每日采样，见第 10 节） |
| `yesterday_usage_confidence` | `strict` / `early` / `missing` |
| `avg_daily_usage_7d_m3` | 近 7 天日均用气 |
| `payment_last_cny` / `payment_last_at` | 最近一笔缴费金额 / 时间 |
| `payment_month_cny` | 当月缴费合计（元） |
| `low_balance` | 余额/欠费/表内余量任一触底为 `true` |
| `snapshot_generated_at` | 快照生成时间 |

**3）看每日采样历史**

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://NAS_IP:8787/api/v1/daily?cust_code=5121542940&days=30"
```

返回 `daily[]`（日期、读数、当日用量、单位、置信度）、`yesterday_usage_m3`、
`yesterday_usage_confidence`、`avg_daily_usage_7d_m3`。

**4）拉最新完整快照**

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://NAS_IP:8787/api/v1/snapshots/latest?cust_code=5121542940"
```

响应就是快照文件原文，响应头 `X-Snapshot-File` 给出文件名。

### 错误码

| HTTP | `error` | 原因 |
|---|---|---|
| 400 | `invalid_cust_code` | 缺少/格式不对的 `cust_code`（只允许字母数字下划线横线，≤32 位） |
| 400 | `invalid_days` | `days` 不是 1–3650 的整数 |
| 401 | `unauthorized` | 没带 token 或 token 不对 |
| 404 | `account_not_found` | 这个户号在数据库和快照里都不存在 |
| 404 | `snapshot_not_found` | 该户还没有快照（等第一次快照生成） |
| 503 | `api_token_not_configured` | `.env` 里 `API_TOKEN` 为空 |

---

## 8. 日常维护

### 常用命令（在仓库根目录下）

```bash
docker compose ps                      # 看状态
docker compose logs -f --tail=100      # 看实时日志（Ctrl-C 退出）
docker compose restart                 # 重启容器（数据不丢）
docker compose stop                    # 停止
docker compose start                   # 再启动
docker compose exec gas-zrds python3 /app/gas_replay.py --all-accounts --sample
                                       # 手动立刻采一次样
```

### 修改采样时间点

`.env` 里这一行就是每天抓取的时间点，可以写一个或多个（逗号分隔）：

```ini
SAMPLE_TIMES=08:20,20:20
```

- 每个时间点抓一次**完整快照**，按时间存档到 `data/archive/<日期>/<HHMM>/`，同时更新每日表
- 建议至少有一个点取 **08:00 之后**（如 08:20）。8 点前的读数算"过早值"，不计入昨日用量
- 启动容器时，若今天已有到点的时间点且还没采过，会立即补采一次；同一天同一点不会重复
- 某个时间点采样失败（断网、token 过期）会每 10 分钟自动重试，直到成功
- 留空则默认 `08:20`

改完重建容器让新环境变量生效（数据都在挂载目录里，不会丢）：

```bash
cd /volume1/docker/gas-replay-zrds
docker compose up -d
docker compose logs --tail=5 | grep 调度启动   # 确认时间点
```

日志示例：

```
调度启动: 每日采样点=08:20,20:20 快照时间=08:10 存档目录=/data/archive
```

`SNAPSHOT_TIME`（默认 08:10）是另一个每天一次的完整快照，专门给 API 读，一般不用动。

注意：`docker compose restart` 只是重启旧容器，**不会应用新的环境变量**，必须
`docker compose up -d`（compose 检测到配置变化会自动重建容器）。

### 更新会话 token（最常见）

在 Mac 上按第 4 节重新生成 `captures/session.json`，然后用 File Station
覆盖群晖上的这个文件：

```
/volume1/docker/gas-replay-zrds/captures/session.json
```

**不需要重启容器。** 下一个采样时间点自动使用新 token。
想立刻验证可以手动执行一次采样命令（见上）。

> 为什么可以直接覆盖：容器挂载的是整个 `captures/` 目录而不是单个文件，
> 脚本写入时是"原子替换"，目录挂载能看到替换后的新文件。

### 更新代码

GitHub 流程（推荐）：本地改完 push，群晖上：

```bash
cd /volume1/docker/gas-replay-zrds
git pull
docker compose up -d          # 改了 app.py/.env/compose 时重建容器
# 依赖变了才需要：docker compose up -d --build
```

不想走 git 的话，也可以直接改群晖上的文件：

| 改了什么 | 怎么做 |
|---|---|
| `gas_replay.py` 或其他业务代码 | 直接覆盖（或 `git pull`），下一轮采样自动生效 |
| `app.py` | 覆盖后 `docker compose restart`（或 `up -d`） |
| `requirements.txt` / `Dockerfile` | `docker compose up -d --build`（需能构建或换新镜像） |

### 备份数据

```bash
docker compose stop                    # 先停，保证数据库一致
# 用 File Station 把 data/ 整个文件夹复制到别处（或 Hyper Backup）
docker compose start
```

`data/` 里有：

- `daily_samples.db`：每日采样数据库（每户每天一行）
- `archive/<日期>/<HHMM>/`：每个采样点的完整快照存档，文件名 `snapshot_户号_时间戳.json`
- `snapshots/`：API 用的最新每日快照
- `.state/`：心跳、今天已采过的采样点标记、今天是否已拍快照的标记（删掉标记会触发重采/重拍）

存档和快照目前不会自动清理，单份约 20KB，按需保留或压缩。

### 开机自启

compose 里已经配了 `restart: unless-stopped`，群晖重启后容器会自动起来。
在 Container Manager 的"项目"里也能看到这个项目。

---

## 9. 接入 Home Assistant（示例）

Home Assistant 的 `configuration.yaml`：

```yaml
rest:
  - resource: "http://NAS_IP:8787/api/v1/summary?cust_code=5121542940"
    headers:
      Authorization: "Bearer 你的API_TOKEN"
    scan_interval: 900
    sensor:
      - name: "燃气账户余额"
        value_template: "{{ value_json.account_balance_cny }}"
        unit_of_measurement: "CNY"
        device_class: monetary
      - name: "燃气剩余气量"
        value_template: "{{ value_json.remaining_gas_m3 }}"
        unit_of_measurement: "m³"
      - name: "燃气表读数"
        value_template: "{{ value_json.meter_reading_m3 }}"
        unit_of_measurement: "m³"
      - name: "今年累计用气"
        value_template: "{{ value_json.year_usage_m3 }}"
        unit_of_measurement: "m³"
      - name: "距下一阶梯剩余"
        value_template: "{{ value_json.tier_remaining_m3 }}"
        unit_of_measurement: "m³"
```

改完重启 Home Assistant 即可。任何能发 HTTP 请求的看板/脚本都能用同样的方式接。

---

## 10. 读数据前必须知道的口径

1. **表内余量的单位看表型**：金额物联网表（如 cardType `5200`）的
   `effeGas` 单位是**元**，气量表的才是方。API 里用 `meter_balance_unit`
   区分（`cny`/`m3`），`remaining_gas_m3` 对金额表已按阶梯价折算好。
2. **阶梯档位看 `year_usage_m3`**（服务端计费累计 `gasQtyUsed`），
   不要用抄表读数自己加总，两者会差几十方。
3. **昨日用气要等采样**：每天 08:00 之后的第一个样本才算"严格值"。
   少于两天的采样历史时，`yesterday_usage_m3` 为 `null`，
   `confidence` 显示 `missing` 或 `early`，这是正常的。
4. **机械表没有实时读数**：像户 `1135603113` 这类没有 `cardNo` 的机械表，
   实时表计字段为 `null`，但账户余额、缴费、抄表用气仍然正常。
5. **时间与单位**：时区 Asia/Shanghai；金额元、气量方。
   快照的 `generated_at` 是抓取时间，`reading_at` 是表计上报时间。

更细的指标方案见 `DATA_COVERAGE.md`。

---

## 11. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `exec format error` | 镜像架构不对（把 arm64 镜像放到了 x86 群晖） | 用仓库根目录的 `gas-zrds-amd64.tar.gz` 重新 `docker load` |
| `docker load` 报 `no such file` | 路径写错 | 绝对路径是 `/volume1/docker/gas-replay-zrds/gas-zrds-amd64.tar.gz` |
| `git pull` 后容器没变化 | 只拉了代码 | `gas_replay.py` 下一轮生效；`app.py`/.env/compose 改动用 `docker compose up -d` 重建容器 |
| `docker compose: command not found` | DSM 太老，没有 compose v2 | 升级到 DSM 7.2 + Container Manager；老版本需删掉 compose 文件顶部的 `name:` 行并用 `docker-compose`（v1） |
| 构建时卡在拉取镜像 | 群晖访问 Docker Hub 不稳 | 不要构建，用离线 tarball：`docker load -i` 后 `docker compose up -d`（不带 `--build`） |
| `docker compose up` 卡在 build | 镜像没加载成功 | 先确认 `docker images` 里有 `gas-zrds:local`，再 `up -d` |
| `/api/*` 全部 503 | `.env` 里 `API_TOKEN` 为空 | 填上 token，`docker compose up -d` 重建容器 |
| 接口 401 | 请求头没带或 token 不对 | 检查 `Authorization: Bearer ...` 和 `.env` 是否一致 |
| 接口 404 `account_not_found` | 户号写错或数据还没生成 | 先调 `/api/v1/accounts` 拿正确户号 |
| 日志出现「获取不到绑定户」/`status=2` | 会话过期 | 重新生成 `captures/session.json` 覆盖到群晖，无需重启 |
| `healthz` 显示 `degraded` | 还没有数据/快照 | 看日志是否采样失败；确认 session 有效；首次快照约在启动后或 08:10 生成 |
| 端口 8787 被占用 | 别的服务在用 | 改 `.env` 的 `API_PORT`，再 `docker compose up -d` |
| 容器时间不对 | 时区 | `.env` 里确认 `TZ=Asia/Shanghai` |
| 容器内看不到新 token | 挂载方式错了（挂成了单文件） | 必须是 `./captures:/session:ro` 目录挂载，见 compose 文件 |

### 找日志里的关键信息

```bash
docker compose logs --tail=200 | grep -E "kept|inserted|replaced|获取不到|sample|snapshot"
```

- `[kept]`：当天已有 08:00 后样本，本次不覆盖（正常）
- `[inserted]`：当天第一份样本
- `[replaced]`：用 08:00 后的样本替换了早上的临时样本
- `[200]`：接口请求成功

---

## 12. 安全与边界

- **只读**：本项目只复现查询接口，API 也没有任何写/下单/支付端点。
- **仅限局域网**：不要把 8787 端口映射到公网。需要外网访问请自行加反向代理 + HTTPS + 更强鉴权。
- **API_TOKEN 就是密码**：别发到公开的地方；怀疑泄露就换一个再 `docker compose up -d`。
- **文件权限**：容器以 root 运行，数据库和快照在群晖上是 `root:600`，
  查看需要 `sudo` 或走 API。
- **session.json 含登录凭证**：不要上传到公开仓库或聊天群。

---

## 附录 A：自己构建镜像（复现我们的构建）

镜像里只有 Python + 依赖，**不含**业务代码；业务代码运行时从群晖目录挂载进去。

在 Mac（装了 Docker Desktop）上：

```bash
cd gas-replay-zrds

# 为 x86 群晖构建 (在仓库根目录执行, 构建上下文就是根目录)
docker build --platform linux/amd64 -t gas-zrds:local .

# 确认架构
docker image inspect gas-zrds:local --format '{{.Os}}/{{.Architecture}}'
# 期望输出: linux/amd64

# 确认镜像里没有业务代码（应该只有空的 /app）
docker run --rm --entrypoint ls gas-zrds:local /app

# 导出离线包 (放在仓库根目录; 已被 .gitignore 排除, 不会进 GitHub)
docker save gas-zrds:local | gzip > gas-zrds-amd64.tar.gz
shasum -a 256 gas-zrds-amd64.tar.gz    # 记录校验值
```

在群晖上校验并加载（把包单独传过去）：

```bash
sha256sum gas-zrds-amd64.tar.gz         # 与 Mac 上的值一致再加载
docker load -i gas-zrds-amd64.tar.gz
```

> 当前这份包的 sha256 为
> `0e59d3aff6765da64fc6474d64508b2fb4f7918109cbb21914741c6be4d6e66b`
> （如果你重新构建，值会变，以实际为准。）
> 也可以把包传到 GitHub Releases，NAS 上 `curl -L` 下载后 `docker load`。

如果群晖能正常访问 Docker Hub，也可以跳过离线包，直接在群晖上：

```bash
cd /volume1/docker/gas-replay-zrds
docker compose up -d --build
```

---

## 附录 B：命令速查

```bash
# —— 群晖 SSH ——
cd /volume1/docker
git clone https://github.com/<你的账号>/<仓库名>.git gas-replay-zrds    # 首次拉代码
cd /volume1/docker/gas-replay-zrds                                     # 进仓库根目录
docker load -i gas-zrds-amd64.tar.gz                                   # 需要离线包时加载镜像
cp .env.example .env                                                   # 首次配置
docker compose up -d                                                   # 启动
docker compose ps                                                      # 状态
docker compose logs -f --tail=100                                      # 日志
docker compose restart                                                 # 重启
docker compose stop / start                                            # 停止 / 启动
docker compose down                                                    # 停止并删除容器（数据保留）
docker compose exec gas-zrds python3 /app/gas_replay.py --all-accounts --sample  # 手动采样

# —— 访问 API ——
curl http://NAS_IP:8787/healthz
curl -H "Authorization: Bearer $TOKEN" "http://NAS_IP:8787/api/v1/accounts"
curl -H "Authorization: Bearer $TOKEN" "http://NAS_IP:8787/api/v1/summary?cust_code=户号"
curl -H "Authorization: Bearer $TOKEN" "http://NAS_IP:8787/api/v1/daily?cust_code=户号&days=30"
curl -H "Authorization: Bearer $TOKEN" "http://NAS_IP:8787/api/v1/snapshots/latest?cust_code=户号"

# —— Mac 上（会话维护）——
python3 refresh_session.py        # 从 WMPF 协议日志刷新 token
python3 import_session.py         # 从 cURL/HAR 导入 token
```
