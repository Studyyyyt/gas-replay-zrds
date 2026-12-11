# 中燃在线 · 家庭能源面板数据方案

> 版本: 2026-12-08 · 实测验证 · 仅只读查询，不含任何下单/支付接口
> 配套: `gas_replay.py`（复现脚本）、`API_PROFILE.md`（接口档案）、`refresh_session.py`（凭证刷新）

## 1. 目标与边界

- 输入: 微信小程序「中燃在线」账号（只读权限）
- 输出: 14 项家庭燃气指标，可用于能源面板 / Home Assistant / 自建看板
- 边界: 只做查询复现；下单、支付、写操作一律不实现

## 2. 数据链路

```text
微信小程序「中燃在线」
  │ wx.login 静默登录 → masToken + sid
  │ HTTPS POST（表单签名 / JSON 头部签名）
  ▼
zrds.95007.com 业务网关
  ▲
  │ 抓取：WMPFDebugger 协议日志
  │
gas_replay.py / 采集器 ──→ captures/session.json（凭证） ──→ 面板 / HA
```

## 3. 已实测数据接口

| 数据 | 接口 | 参数 | 关键返回 |
|---|---|---|---|
| 绑定户列表 | `/crm_controller/user/getBindGasCustList` | userId, state=1 | custCode, custName, address, orgCode |
| 客户信息/余额 | `/crm_controller/user/findCustInfoByCustCodeAndCustName` | custCode, custName | newCountMoney, oweMoney, qtyBalance, cardNo, cardType, metertype |
| 表计实时 | `/zrmgr_iot/meterInfo/queryLatestMeterInfo.do` | icCardCode | effeGas, gas, dataTime |
| 用气记录 | `/crm_controller/user/getGasConsumption`（JSON） | custCode, custName, startTime:YYYYMM, endTime:YYYYMM | gasConsumptionList: thisYmd, thisRead, thisReadGq, lastMrNum, remainGas, amtYm |
| 阶梯气价 | `/crm_controller/iccz/getUserPriceInfoForHsh` | custCode | gasPrice, fromCal, endCal, zoneid |
| 阶梯累计/购气试算 | `/controller/iccz/getCustBuyGasTierListByAmount.do` | custCode, amount, cardNo, envir | gasQtyUsed, avgGasPrice, lstTieredPricingInfo, acctBal |
| 缴费记录 | `/crm_controller/payfee/getPaymentLogForHsh` | custCode, startTime, endTime | paymentno, amount, paydesc, salesdeptname, recordmonth |
| 站内消息 | `/crm_controller/wechatPublishInfo/getMessageList`（JSON） | userId | title, content, msgType, createTime |
| 公众号公告 | `/crm_controller/wechatPublishInfo/getWechatPublishInfoListByOrgCode` | orgCodes | title, contentUrl, sentTime, groupName |

## 4. 面板指标映射（14 项）

状态: ✅ 直接可用 / 🟡 需本地累计 / ⚠️ 部分可用

| # | 指标 | 状态 | 数据来源 | 口径/算法 |
|---|---|---|---|---|
| 1 | 账户余额（云端实时） | ✅ | findCustInfo.newCountMoney | 云端台账，已含当月缴费/用气 |
| 2 | 欠费 | ✅ | findCustInfo.oweMoney | 余额为负时取绝对值显示「账户欠费」 |
| 3 | 剩余气量 | ✅ | 双口径（见 §5.2） | 余额÷当前阶梯价；金额表 effeGas 为元，快照折算为方 |
| 4 | 当前阶梯气价 | ✅ | getUserPriceInfoForHsh + gasQtyUsed | 按年度累计用量匹配档位（示例: 2.86 元，0-1480 方档） |
| 5 | 距下一档还有多少方 | ✅ | endCal − gasQtyUsed | 示例: 1480 − 1136.38 = 343.62 方 |
| 6 | 最近一期抄表用气（上个月） | ✅ | getGasConsumption 按 amtYm 聚合 | 示例: 上月两笔抄表 21 + 24 = 45 方 |
| 7 | 今年累计用气 | ✅ | getCustBuyGasTierListByAmount.gasQtyUsed | 计费口径（阶梯匹配用），示例 1136.38 方 |
| 8 | 近 12 个月用气 | ✅ | getGasConsumption startTime/endTime | 每月 1-2 笔抄表，按月求和 |
| 9 | 燃气表读数（device_class: gas） | ✅ | queryLatestMeterInfo.gas | 累计读数，示例 1517.47 方 |
| 10 | 读数滞后天数 | ✅ | now − dataTime | 示例: 上报于 05:15 → 约 0.5 天 |
| 11 | 最近结算日用量 | ✅ | `gas_replay.py --sample` → `data/daily_samples.db` | 表计读数逐日差值；`unbilled_usage_m3` = 当前读数 − 上次抄表 |
| 12 | 昨日用气量（严格单日差） | ✅ | 本地每日采样（08:00 后首样本） | `analysis.yesterday_usage_m3`；08:00 前标记 unknown/early |
| 13 | 缴费（最近一笔+本月合计+明细） | ✅ | getPaymentLogForHsh | 示例: 最近一笔 2700.00，本月合计 2700.00 |
| 14 | 停气通知 | ⚠️ | getMessageList（站内消息） | 个人消息已通；停气公告接口存在，页面参数待抓取 |

**覆盖结论：13 项已满足（其中第 11、12 项依赖本地每日采样器），1 项部分满足（停气公告）。**

## 5. 三个口径约定

1. **阶梯档位用 `gasQtyUsed`**（服务端计费累计），不要用抄表读数求和。实测两者会差（1136.38 vs 1338），档位必须跟服务端一致
2. **剩余气量双口径**：
   - 公式口径: 账户余额 ÷ 当前阶梯价（示例余额 0 时为 0）
   - 表内口径: 金额型表（如 cardType `5200`）`effeGas` 是元，`remaining_gas_m3 = effeGas ÷ 当前阶梯价`；气量型表 `effeGas` 直接是方
   - 实例: 本户为金额物联网表，`effeGas=-0.01 元` → 剩余气量折算为 0
   - 面板建议展示表内口径，公式口径失真
3. **时间与单位**：金额元、气量方、时区 Asia/Shanghai；抄表是半月级，日粒度由 `python3 gas_replay.py --sample` 每日采样补齐（08:00 后首样本为严格值）

## 6. 统一输出示例（面板 JSON）

```json
{
  "account_balance": 0.00,
  "arrears": 0,
  "meter_balance_cny": -0.01,
  "remaining_gas_m3": 0.0,
  "tier_price": 2.86,
  "tier_remaining_m3": 343.62,
  "last_meter_usage_m3": 21,
  "unbilled_usage_m3": 22.53,
  "year_usage_m3": 1136.38,
  "meter_reading_m3": 1537.53,
  "reading_lag_days": 0.27,
  "yesterday_usage_m3": null,
  "payment_last": 2700.00,
  "payment_month": 2700.00
}
```

## 7. 凭证生命周期与刷新

- 会话凭证: `masToken`（accessToken）+ `sid`（x-mas-app-info），重新登录会立即轮换旧凭证
- 无显式过期时间字段；`/wisdom/auth/checkMasInfo` 可探测有效性（实测至少 29 小时）
- 刷新方式（最快 2 步）:
  1. 微信打开小程序 → 进燃气服务页（自动静默登录，无需点按钮）
  2. `python3 refresh_session.py`
- 常驻模式: `python3 refresh_session.py --watch`，之后打开小程序即自动更新 `captures/session.json`
- 凭证文件权限 600，不入库

## 8. 远程读取（Docker API）

群晖单容器部署后（仓库根目录的 `docker-compose.yml`），面板/HA 可直接通过只读 HTTP API 取数
（Bearer Token 鉴权，无下单/支付端点）：

- `GET /api/v1/summary?cust_code=...` — §6 的扁平化指标（余额/表计/阶梯/用气/缴费/昨日/7 日均值）
- `GET /api/v1/daily?cust_code=...&days=90` — 每日采样历史（`daily[]`、`yesterday_usage_m3` 等）
- `GET /api/v1/snapshots/latest?cust_code=...` — 最新完整存档 JSON
- `GET /healthz` — 无需鉴权，探活

容器部署时，每个采样点（`.env` 的 `SAMPLE_TIMES`，可多个）还会把完整快照按
`data/archive/<日期>/<HHMM>/` 存档，便于离线分析。部署与字段细节见 `DOCKER.md`。

## 9. 后续计划

- [x] 每日采样器：`python3 gas_replay.py --sample` 记录读数/余额到 SQLite（08:00 后首样本生效）→ 补齐第 11、12 项
- [ ] 打开一次「停气公告」页面，抓取参数 → 补齐第 14 项
- [x] 面板接入：Docker 单容器 + 只读 API（§8），按 §6 JSON schema 输出
