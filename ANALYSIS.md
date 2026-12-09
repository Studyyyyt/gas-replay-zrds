# 中燃在线小程序 (wx2082cbdc25b3b8e6) 请求分析

分析日期: 2026-12-08。数据来源: WMPFDebugger PROTOCOL_DEBUG 抓包 + wxapkg 静态解包。

## 业务 API

- 网关: `https://zrds.95007.com`（中燃数字服务），POST 为主
- 已捕获查询接口:
  - `/crm_controller/user/getBindGasCustList` — 绑定户列表
  - `/crm_controller/user/findCustInfoByCustCodeAndCustName` — 户号+姓名查客户信息
  - `/crm_controller/payfee/getPaymentLogForHsh` — 缴费记录（燃气缴费相关）
  - `/crm_controller/wechatPublishInfo/getMessageCountNoRead` — 消息数（JSON body，无签名）
  - `/zrmgr_iot/meterInfo/queryLatestMeterInfo.do` — 表计最新信息（POST `icCardCode=<cardNo>`，**无签名**）

## 余额字段（燃气缴费 → 去充值页）

页面模板源码定位（`miniprogram_src/pages-gas-service/app-service.js` 2996 行附近）:

```
账户余额 = newCountMoney                      （有值时直接用）
         = countMoney + awardMoney - oweMoney （newCountMoney 为空时兜底）
           来源: findCustInfoByCustCodeAndCustName 响应 data
标签: v>=0 显示「账户余额」，v<0 显示「账户欠费」（取绝对值）

表内余额/表内气量 = effeGas                   （来源: queryLatestMeterInfo.do）
icCardCode = findCustInfo 响应的 cardNo
标签按表类型切换: 金额型表「表内余额（元）」￥，气量型表「表内气量（方）」m³
```

实测（户号 5121542940）: 账户余额 newCountMoney=0.00 → 0.00 元；effeGas=57.37；
queryLatestMeterInfo 另返回 gas=1517.47（累计气量）、dataTime（上报时间）。

findCustInfo 响应其余关键字段: qtyBalance=2484.88（账户金额，页面未直接展示）、
qtyMeterBalance=6810、cardType=5200（华通民用表）、meterNo、purchTimes（购气次数）。

## 签名算法（已验证 8/8 样本）

逆向自主包 `app-service.js` 的 `L()` 函数:

```
signature = md5(seed + "yph1234567890" + timeStamp)
seed 优先级: autoSrvId > custCode > compcode > compCode > userId > mobile
timeStamp = Date.now() 毫秒时间戳, 与 signature 一起追加到表单参数末尾
```

变体: 部分 SDK 接口用 `sign = md5(param + "yphsh1234567890" + timeStamp)`（盐不同，yphsh 前缀）。

## 请求头（会话凭证）

| Header | 值 | 说明 |
|---|---|---|
| userId | 77646655 | 登录用户 |
| accessToken | a2a4c7d6...ce457 | 登录态，过期需重抓 |
| x-mas-app-info | aaahg10001/... | 微信云托管网关签名，服务端校验 |
| accessFrom | yphpaymp | 渠道标识 |

## 抓包方式

wxapkg 包路径（radium）:
`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/users/<hash>/applet/packages/wx2082cbdc25b3b8e6/123/`

V1MMWX 加密: PBKDF2(appid, "saltiest", 1000) → AES-256-CBC 解前 1023B，余量 XOR 0x65。
解包工具: `tools/wxapkg_decrypt.py` + `tools/wxapkg_unpack.py`，源码在 `miniprogram_src/`。

网络抓包: `WMPF_PROTOCOL_DEBUG=1 node src/index.js`，payload 落盘后 grep
`payload: '{"method":"Network.`，成品在 `captures/gas_zrds_requests.json`。

## Python 复现

`gas_replay.py` — 仅查询类接口，实测均返回 200 真实数据:
getBindGasCustList / findCustInfoByCustCodeAndCustName / queryLatestMeterInfo.do / getPaymentLogForHsh。
余额复现见 `query_balance()`，同「去充值」页展示逻辑。
下单/支付写接口未实现、不应实现。

抓包提取: `extract_network_events.py /tmp/wmpf_debug.log`（用法见 README）。

## 遗留

- `/tmp/wmpf_debug.log` 7GB 原始协议日志（含 hex dump），重启自动清理
- 调试器当前以 PROTOCOL_DEBUG=1 运行，持续落盘该日志
- accessToken 会过期，复现脚本报 401/业务码异常时重新抓包更新 SESSION
