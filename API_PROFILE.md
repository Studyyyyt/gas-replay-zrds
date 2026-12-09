# 中燃在线 (wx2082cbdc25b3b8e6) 接口特征档案

采集日期: 2026-12-08。来源: WMPFDebugger 协议抓包 + wxapkg 解包静态分析。
用途: 后续对中燃系小程序 (95007/zrds) 分析时直接复用，不必重新逆向。

## 1. 应用指纹

| 项 | 值 |
|---|---|
| appid | `wx2082cbdc25b3b8e6` |
| 项目名 | 中燃在线发布版 (uni-app, wot-design-uni 组件库) |
| 技术栈 | uni-app (Vue3) + uniCloud/umeng/bonree SDK，分包 `pages-gas-service` |
| 业务网关 | `https://zrds.95007.com`（中燃数字服务） |
| 静态资源 | `https://img.95007.com` |
| 品牌 | 中国燃气 / 95007 / 中燃 (yph = 亿蜂支付? accessFrom=yphpaymp) |

## 2. 请求规范

- 均为 **POST**，两种 content-type:
  - `application/x-www-form-urlencoded`（绝大多数业务接口）
  - `application/json`（少量，如 wechatPublishInfo/getMessageCountNoRead）
- 签名参数追加在表单末尾: `timeStamp=<毫秒>&signature=<32位hex>`
- 日期参数格式 `YYYYMMDD`（如 startTime=20260101）

### 必带请求头（会话凭证）

| Header | 说明 |
|---|---|
| `userId` | 登录用户 ID（数字串） |
| `accessToken` | 登录态 token（32 hex），过期即 401/业务拒绝 |
| `x-mas-app-info` | 微信云托管网关签名（响应头 `masinfo` 会回显同值） |
| `accessFrom` | 渠道标识，此应用固定 `yphpaymp` |
| `platform` | 固定 `mp-weixin` |

### 2.1 服务端实际校验（2026-12-08 实测）

- 会话钥匙是 **`x-mas-app-info`**（masinfo/sid）: 缺失即 `status=2 获取不到用户id`；`accessToken` 在读接口 / checkMasInfo / keyAccount 上均不校验；`userId` 头、`platform`、`accessFrom` 可省略（客户端照常带）
- 表单签名接口: `timeStamp` 必须存在且 **13 位**（旧时间戳不校验新鲜度）；`signature` 必须存在非空，但**不校验值**（乱填 32 个 0 也通过）。为兼容服务端以后收紧，仍按 §3 正确计算
- body 必须包含 seed 字段（如 userId / custCode），否则返回「获取不到验签参数」
- 变体 D: **真校验**签名值 + 时间戳新鲜度（旧 ts 返回 `code=400 请校准您的系统时间后重试`）；`checkMasInfo` 例外，不校验签名值
- 无签名接口: `queryLatestMeterInfo.do` 只需 `icCardCode`，会话头全部可省；`getMessageCountNoRead` 需要 `x-mas-app-info`（缺则「缺少用户数据」）

## 3. 签名算法（核心特征，已 8/8 样本验证）

### 变体 A — postWithSign（主用，盐 `yph1234567890`）

```
signature = md5(seed + "yph1234567890" + timeStamp)
timeStamp = Date.now() 毫秒
seed 取值:
  1. 接口层显式指定的字段 (见 §4 表格 "seed 列")
  2. 未指定时自动回退链: autoSrvId > custCode > compcode > compCode > userId > mobile
     (取请求参数中第一个非空的)
```

源码位置: 主包 `app-service.js` 的 `L()` 函数（9612 行附近）。

### 变体 B — 盐 `yphsh1234567890`

```
param = "custCode=" + custCode
sign  = md5(param + "yphsh1234567890" + timeStamp)
```
出现于表具充值流程（9612 行 `1===a` 分支），特征是参数名 `sign` 而非 `signature`，且有 `param` 字段。

### 变体 C — httpPostWithSignAndEncrypt（AES 加密接口）

- 接口前缀 `/wisdom/gasinfo/*`（手机号、地址等个人敏感数据）
- AES-128-**ECB** + **Pkcs7**，密钥硬编码: `b840fc02d5240454`（16 字节 ASCII）
- 源码: 主包 9633 行，`CryptoJS.AES.encrypt(data, Utf8.parse(key), {mode: ECB, padding: Pkcs7})`
- 解密侧 9573 行同样式

### 变体 D — JSON body + 请求头签名（`httpPostWithSignAndEncrypt`，实测验证）

- 适用: `/wisdom/keyAccount/*`、`/wisdom/gasplan/*`、`/wisdom/auth/*`（大账户/气量计划/登录态校验）
- body 为 **JSON**（application/json）；`timeStamp` 和 `signature` 放**请求头**
- 算法（源码 `utils/http.js` 的 `httpPostWithSignAndEncrypt`）:

```
signature = md5(encodeURIComponent(JSON.stringify(sortKeys(params))) + x-mas-app-info + timeStamp)
```

  - `sortKeys` 为递归按键名排序（源码 `b()`；发送的 body 保持原 order，签名用排序后的）
  - 盐位是**整串 x-mas-app-info**（含登录 sid），不是固定盐
- 响应信封含 `flag`；`flag=1` 时 `data` 为 AES 密文。解密（实测验证）: AES-128-ECB + Pkcs7，key ASCII `40AE87E0B3D1E762`，输入 base64
- 验证样本: `{userId:77646655, openId:...}` + x-mas-app-info(sid=57341...) + ts=1796716771263 → `3dd9b1d69dda13114affb077304fead0` ✓

### 不签名的接口

`zrmgr_iot/*`（IoT 表计）走 `c.http.post` 无签名; `tracking/*` 埋点无签名; 登录接口 `/user/checkCodeLogin`、`/user/codeLogin`、`/pay/auth/jscode2session` 也无签名。

## 4. 接口清单

### 4.1 已实测验证（抓包 + Python 复现 200）

| 接口 | seed | 参数 | 响应关键字段 |
|---|---|---|---|
| `/crm_controller/user/getBindGasCustList` | userId(回退) | userId, state=1 | data[]: custCode, custName, address, orgCode |
| `/crm_controller/user/findCustInfoByCustCodeAndCustName` | custCode | custCode, custName(URL编码) | data{}: 见 §5 |
| `/zrmgr_iot/meterInfo/queryLatestMeterInfo.do` | 无签名 | icCardCode (=findCustInfo 的 cardNo) | data{}: effeGas, gas, dataTime |
| `/crm_controller/payfee/getPaymentLogForHsh` | custCode | startTime, endTime (YYYYMMDD), custCode | data[]: paymentno, amount, paydesc... |
| `/user/checkCodeLogin` | 无签名(JSON) | {code: 微信code, types: 1} | data: "true"/1 = 可登录 |
| `/user/codeLogin` | 无签名(JSON) | {code: 微信code, types: 1} | status=1, data(用户档案: id/mobile...), masToken, sid |
| `/pay/auth/jscode2session` | 无签名(表单) | code=<微信code> | unionid, openId, accessToken(支付auth用) |
| `/wisdom/keyAccount/getKeyAccountInfo` | 变体 D | JSON {userId, openId} | flag=1 加密 data: 大账户绑定列表（本账号为空数组） |
| `/crm_controller/user/getGasConsumption` | custCode | JSON {custCode, custName, startTime:YYYYMM, endTime:YYYYMM} | data.gasConsumptionList[][]: thisYmd / thisRead / thisReadGq(本期用气) / lastMrNum / remainGas / amtYm |
| `/crm_controller/iccz/getUserPriceInfoForHsh` | custCode | {custCode} | 阶梯价 data[]: gasPrice / fromCal / endCal / zoneid |
| `/controller/iccz/getCustBuyGasTierListByAmount.do` | custCode | {custCode, amount, cardNo, envir} | gasQtyUsed（当年阶梯累计）/ avgGasPrice / lstTieredPricingInfo / acctBal |
| `/crm_controller/wechatPublishInfo/getMessageList` | userId | JSON {userId} | 站内消息: title / content / msgType / createTime / custCode |
| `/crm_controller/wechatPublishInfo/getWechatPublishInfoListByOrgCode` | userId | {orgCodes} | 公众号文章: title / contentUrl / sentTime / groupName |

### 4.2 源码发现、未实测（同签名体系，按需启用）

| 接口 | seed | 说明 |
|---|---|---|
| `/crm_controller/user/findCustCodeInfoByMeter` | meterNo | 按表号查户 |
| `/crm_controller/user/getGasConsumption` | custCode | 用气量 |
| `/crm_controller/user/getMeterInfo` | custCode | 表具信息 |
| `/crm_controller/user/customerVolumedSelf` | custCode | 报数 |
| `/controller/payfee/getUnionpayLogForMp.do` | payOrderNO | 银联缴费记录 |
| `/controller/iccz/getCustBuyGasTierListByAmount.do` | ? | 阶梯价(按金额) |
| `/controller/iccz/getCustBuyGasTierListForMp.do` | ? | 阶梯价 |
| `/controller/payfee/getGasPriceLevelFeeForMgr.do` | custcode | 气价等级 |
| `/controller/user/getPushState.do` | custCode | 推送状态 |
| `/crm_controller/iccz/getUserPriceInfoForHsh` | ? | 用户价格信息 |
| `/crm_controller/payfee/isEntrustForHsh` | custCode | 代扣委托状态 |
| `/zrmgr_iot/meterTask/queryMeterTaskForApp.do` | 无签名 | 购气任务查询 |
| `/zrmgr_iot/meterTask/saveMeterTask.do` | 无签名 | 购气任务下发（**写接口**） |
| `/controller/crm/getStopGas.do` | 无签名 | 停气公告列表（页面在未下载分包，参数未捕获；当前返回暂无数据） |
| `/controller/crm/getNotices.do` | 无签名 | 公告列表（同上） |
| `/controller/payfee/getGasPriceLevelFeeForMgr.do` | custcode(小写, 显式 seed) | 阶梯气费明细；需 YM 参数（参数名未确认） |
| `/controller/iccz/getCustBuyGasTierListForMp.do` | custCode | 按量购气试算 {custCode, buyqty, cardNo, envir}（实测 buyqty 报错，envir 取值待确认） |

### 4.3 支付下单接口（**只记录特征，禁止复现**）

`wxGasPayForMp` / `wxYwPayForMp` / `getPayMentWxlpTNForMp` / `getPayMentWXTNForMp.do` /
`getPayMentWXScanForMp.do` / `getPayMentWxlpForMp` — seed 均为 custCode 或 payOrderNO。

### 4.4 加密接口（变体 C，密钥见 §3）

`/wisdom/gasinfo/getCustMobileInfo` / `handleMobile` / `handleMobileForAli` / `queryAddress`

### 4.5 登录流程与登录态（实测）

- 小程序启动/进燃气页: `uni.login({provider:'weixin', scopes:'auth_base'})` → 微信一次性 code
- `POST /user/checkCodeLogin {"code":..., "types":1}` → data "true"/1 表示账号可登录
- `POST /user/codeLogin {"code":..., "types":1}` → `masToken` + `sid` + `data`（用户档案: id / mobile / userState / inviteCode / lastLoginIp 等）
- 会话头: `x-mas-app-info = "aaahg10001/" + sid`, `accessToken = masToken`, `userId = data.id`
- 静默续期: 小程序 onLaunch 时 `checkToken()`（checkMasInfo）失败则自动重跑 wx.login 登录，用户无感
- **同一端重新登录会轮换该端的 masToken 并使该端旧 token 失效**（实测: 同机旧 token 返回 status=2「获取不到用户id」）；**不同端会话可并存**——实测手机 session（签发 2026-12-03 22:44）到 2026-12-09 仍有效（≥5.65 天），期间 Mac 多次登录未使其失效
- **过期时间**: 响应无 expiresIn/TTL 字段，客户端也无本地过期逻辑，服务端说了算。sid 第 2 段 = 32 hex + 13 位毫秒签发时间戳；实测手机 session 存活 ≥5.65 天仍有效，上限未知；同端重新登录会立即作废该端旧凭证
- **有效性探测**: `POST /wisdom/auth/checkMasInfo`（变体 D，body `{}`）→ `success:true, message:"token有效"`；失效时返回 false，可据此判定
- 本地不可复现登录: code 由微信客户端签发、一次性、约 5 分钟有效，服务端兑换；脚本只能复用抓到的 masToken 直到被下一次登录轮换/服务端过期

## 5. 响应规范与关键字段

信封: `{"status": "1"=成功, "message": ..., "data": ...}`（data 可能是数组或对象）

`/wisdom/*`（变体 D）信封不同: `{code, requestid, success, message, flag, data}`；`flag=1` 时 `data` 为 AES 密文（密钥见 §3 变体 D）。

### findCustInfoByCustCodeAndCustName 的 data（余额/表具核心字段）

| 字段 | 含义 | 实测样例 |
|---|---|---|
| `newCountMoney` | **账户余额（去充值页展示值）**，为空时用 countMoney+awardMoney-oweMoney | "0.00" |
| `countMoney` / `awardMoney` / `oweMoney` | 预存 / 赠送 / 欠费 | 0.00 / 0 / 0 |
| `qtyBalance` | 账户金额（页面未直接展示，备用） | "2484.88" |
| `qtyMeterBalance` | 表内金额（备用，疑似分单位） | "6810" |
| `cardNo` | **IC 卡号 = queryLatestMeterInfo 的 icCardCode** | "0275001062688848" |
| `cardType` / `modelCode` / `meterFormCode` / `metertype` | 表具型号信息（决定 effeGas 单位是元还是方） | 5200 / 52000011 |
| `purchTimes` / `meterNo` / `fee` | 购气次数 / 表号 / 表编号 | 17 |

### queryLatestMeterInfo.do 的 data

| 字段 | 含义 |
|---|---|
| `effeGas` | **表内余额（元）或表内气量（方）**，单位由表类型决定，页面模板 2996 行按 `metertype` 切换 |
| `gas` | 累计气量 |
| `dataTime` | 表数据上报时间 |
| `valveState` / `volt` / `temperature` / `pressure` | 阀门/电压/温度/压力（物联网表） |

## 6. 环境取证特征（wxapkg 解包）

### 包位置（macOS radium 运行时）

```
~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/users/<user-hash>/applet/packages/<appid>/<version>/
├── __APP__.wxapkg            # 主包 (app-service.js 1.16MB 业务逻辑 + app-wxss.js)
└── _<subpackage>_.wxapkg     # 分包 (视图层 + 分包逻辑)
```

### V1MMWX 解密参数

```
magic: "V1MMWX" (6 字节)
key   = PBKDF2-HMAC-SHA1(password=<appid>, salt="saltiest", 1000 iter, 32B)
iv    = "the iv: 16 bytes"
明文  = AES-256-CBC-decrypt(raw[6:1030]) 的前 1023 字节
      + XOR(raw[1030:], K)    K 为单字节 XOR key
```

- 本 appid 实测 K=`0x65`（不同 appid 可能不同，工具会暴力破解自动推导）
- 解密后裸格式: 首字节 0xBE；**索引表从偏移 0x12 开始**（非标准的 [2:6]=u32 结构，用贪婪扫描解析）
- 工具: `tools/wxapkg_decrypt.py`（含 K 自动推导）+ `tools/wxapkg_unpack.py`

### CDP/调试环境特征

- WeChatAppEx 无 `--remote-debugging-port`，CDP 只能经 WMPFDebugger（frida patch → 9421 → 62000 代理）
- 协议层无 sessionId/targetId 路由: `Runtime.evaluate` 永远落在**渲染层**（page-frame.html，无 `wx`/`getApp`），AppService worker 不可达 → JS hook 方案死路
- 可行抓包路径: `WMPF_PROTOCOL_DEBUG=1 node src/index.js`，日志 grep `payload: '{"method":"Network.`
- requestId 跨连接复用（1.1/1.2...），关联响应必须按 requestTime 顺序匹配
- response body 默认不落盘，只有 DevTools 前端点开请求触发 `Network.getResponseBody` 才有

## 7. 噪声域名清单（抓包时过滤）

```
report-online.sh.wxgateway.com   # 微信 SDK 上报
umini.shujupie.com / ulogs.umeng.com / pslog.umeng.com / ucc.umeng.com  # 友盟
sdkupload.bonree.com             # 博睿监控
ap-shanghai.cls.tencentcs.com    # 腾讯日志
sh.servicewechat.com / servicewechat.com  # 微信本体
wxac1/2.dcloud.net.cn / cdn1.dcloud.net.cn  # uniCloud
api.bspapp.com                   # uniCloud
at.alicdn.com                    # 图标字体
restapi.amap.com                 # 高德
```

## 8. 复用入口

- 签名+请求实现: `gas_replay.py`（`sign()` / `post()` 直接复用）
- 机器可读档案: `api_profile.json`
- 抓包提取: `extract_network_events.py`
- 源码检索: `miniprogram_src/app-service.js`（API 层集中在 9531 行附近）、`miniprogram_src/pages-gas-service/app-service.js`（页面逻辑，余额模板在 2996 行附近）
