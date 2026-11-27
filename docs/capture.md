# 抓包接入指南

这个工具不破解、不登录、不绕验证码。它用的是**你自己微信里已经登录的会话**：
你在微信里打开一次挂号页，把那次“查号源”的请求原样抓下来，工具之后拿着这份
登录态定时重放。所以接入任何一个新医院，核心工作只有一步：**抓到那条查询请求**。

## 一、准备工具

macOS 上推荐 [Proxyman](https://proxyman.io)（免费版够用），也可以用它自带的
iOS 抓包；Windows 用 Charles。命令行党可以用 mitmproxy。

手机和电脑连同一个 Wi-Fi，手机 Wi-Fi 设置里填电脑的 HTTP 代理（默认 9090 或 8888）。

### iPhone 证书

1. 手机浏览器打开 `http://proxy.man/ssl`（Proxyman）或 `chls.pro/ssl`（Charles），
   下载并安装描述文件；
2. 设置 → 通用 → 关于本机 → 证书信任设置 → 打开对应开关；
3. 回到 Proxyman，确认能抓到 `*apple.com` 之类的流量。

### Android 注意

Android 7 以上默认不信任用户证书，微信可能抓不到 HTTPS。可选：

- 用 Android 7 以下的旧机；
- 用带 root 的模拟器，把证书装进系统证书目录；
- 用 HTTP Toolkit 的 adb 方案。

## 二、抓“查号源”的请求

1. 打开微信，进入公众号：
   - **上海新华医院** → 底部「门诊住院」→「门诊预约」；
   - **复旦大学附属儿科医院** → 底部「门诊服务」→「预约挂号」。
2. 在页面里选科室、选日期，让**号源列表/排班表真正显示出来**。
3. 回到 Proxyman，在左侧按域名过滤，找返回 JSON 的那几条。重点看：
   - URL 里带 `schedule`、`dept`、`reg`、`appoint`、`reserve`、`source`、`list`；
   - 响应里能看到 `date`、`remain`、`surplus`、`doctor`、`period` 之类字段；
   - 响应条数和页面上显示的号源条数对得上。
4. 如果一次请求只返回“某天有没有号”，再点开具体日期/医生，抓第二条“时段详情”的请求。
   两条都抓下来，一条查总量，一条查时段。

> 复旦儿科的 H5 在 `h5.wdjky.com`（健康云 / 小布医生 2.0）。
> 新华的 H5 入口是 `https://xinhua.51tingyi.com/home/index`：
> 根路径会 404，`/home/index` 会 302 到 `open.weixin.qq.com` 做网页授权（appid
> `wx0c67949308538c9c`），所以**必须在微信里打开**，电脑浏览器只会看到“请在微信客户端打开”。
> 域名不重要，认返回结构就行。

## 三、导出并导入

在 Proxyman 里右键那条请求 → **Copy → Copy as cURL**；Charles 是
**Copy cURL Request**。然后：

```bash
pbpaste | hmt import-curl --hospital xinhua
```

Windows / Linux 用文件：

```bash
hmt import-curl --hospital xinhua --file req.txt
```

工具会自动做三件事：

- 把 URL / 表单 / JSON body 里的日期值替换成 `{{date}}`；
- 把 `deptCode`、`deptId`、`departmentId` 这类参数替换成 `{{dept_id}}`；
- 把 Cookie 单独存进 profile，并提示你不要提交到 git。

如果参数名不叫这些（比如 `ksdm`、`ghrq`），手动改一下 `profiles/xinhua.yaml` 即可。

## 四、试请求 + 自动猜字段

```bash
hmt probe --hospital xinhua --save
```

它会用你的登录态真发一次请求，打印响应，并猜出：

```yaml
extract:
  items: data.list
  fields:
    date: scheduleDate
    period: periodName
    remaining: remainCount
    doctor: doctorName
```

`--save` 会写回 profile，然后立刻按这个映射查一遍。猜错了就手动改
`profiles/xinhua.yaml` 里的 `fields`，再 `hmt check`。

确认没问题后，把 `config.yaml` 里对应 target 的 `adapter: mock` 改成 `adapter: generic`。

## 五、科室列表（可选）

如果抓到了科室列表接口，把 `departments` 段填进 profile（参考
`profiles/example.yaml`），就能：

```bash
hmt depts --hospital xinhua
```

没抓到也不影响：直接在 `config.yaml` 里写科室名和 `dept_id`。

## 六、登录态会过期

Cookie / token 一般几小时到几十天不等。过期后的表现是：`hmt check` 报
401/403，或者提示“登录/过期/未授权”。处理办法就是**重新抓一次**，再
`hmt import-curl --force` 覆盖 profile。工具会保留 `extract`，不用重新猜字段。

如果这家医院每次都要短信验证码，工具不会去绕，只能手动续期。

## 七、小程序怎么办

先按上面的方法试：手机微信打开小程序时，部分流量会走系统代理，能抓到；抓不到的话，
需要 Proxifier 之类的全局转发，或者 Android 模拟器 + 系统证书。

小程序通常还会带 `wx.login` 换来的 code / session，以及可能的签名参数。这种情况下
抓包仍然能拿到一次可用的请求，但有效期可能更短。先抓，抓到后用 `hmt probe` 验证。

## 八、边界

- 只发查询请求，不调用提交订单/锁号的接口；
- 轮询间隔默认 2 分钟，放号窗口 15 秒，别改成每秒；
- 不破解签名、不绕验证码、不 hook 微信客户端；
- profile 等于你的登录态，别外传，别提交 git。

## 九、新华专用适配器（已接好）

新华的 `/common/api` 返回的是 `{t, d}` 加密包，`d` 需要用站点自己的
`js/xh_crypto.js` 解密。程序里已经带了这份 JS 和 Node 解密脚本：

- `hmt/decrypt/xh_crypto.js`
- `hmt/decrypt/decrypt.js`

所以新华不需要手动映射字段，走的是专用 adapter（`adapter: xinhua`）：

1. `/common/api?cmd=DoctorList&...&selectday=YYYY-MM-DD` 取当天出诊医生；
2. 对每个医生 `/common/api?cmd=DoctorDetailMerge&doctorid=...` 取完整排班；
3. 过滤 `date == 目标日期` 且 `status == 2`（预约）的时段，读出上午/下午/夜间、
   门诊类型、余号和挂号费。

登录态过期时，界面里重新粘贴一次 cURL 即可更新 Cookie；不要删 `profiles/xinhua.yaml`。

新华的院区在接口里是 `hospitalid`：杨浦 `34`、奉贤 `310`。两个院区的科室代码不同，
界面会根据院区自动拉 `HospitalSectionData` 并填好科室下拉框。

## 十、复旦儿科（已接入）

复旦的 H5 在 `h5.wdjky.com`，接口是 `/gw/palm-hospital-*`：

- 登录：`palm-hospital-login-platform-exempt-login` 返回 `token`、`accountId`、`userId`；
- 科室：`appointment-dept-list` / `register-dept-list`；
- 医生：`appointment-resource-list` / `register-resource-list`；
- 排班：`appointment-resource-scheduling-list-by-picker-days`（自助预约，一次返回 28 天）/
  `register-resource-scheduling-list-days`（当日挂号）。

请求体是 SM2 加密的 `data` + `palmSign`；响应里 `scheduleId`、`remainNum`、`scheduleDate`
等字段用请求里带的 RSA 公钥加密。程序里已经带好这些逻辑（`hmt/adapters/fudan.py`、
`hmt/fudancrypto.py`、`hmt/jscrypto/`），不需要手动解密。

复旦的 token 过期后，在界面「接入真实号源」选复旦、粘贴一条带 `token` 的 cURL，
「导入并测试」会更新 token 并保留适配器。

复旦全科室有 31 位医生，逐个查会慢且可能限流；建议指定医生。

## 十一、probe 失败了怎么判断

| 现象 | 大概率原因 | 处理 |
|---|---|---|
| HTTP 401 / 403 | 登录态过期 | 重新抓包，`hmt import-curl --force` |
| 返回 HTML / 验证码页 / “访问异常” | WAF 风控 | 降低频率；抓包和运行放在同一网络；隔一段时间再试 |
| JSON 里 `code` 非 0 / “签名错误” | 接口带 sign，且 sign 绑定了日期/参数 | 通用 adapter 解决不了，需要单独写签名逻辑（把请求发我） |
| `extract.items` 找不到列表 | 字段路径填错 | 看 `probe` 打印的 JSON，手改 `profiles/xxx.yaml` |
| 列表找到了但都是 0 条 | 当天确实没号，或 remaining 字段映射错 | 换一天再 probe；检查 `fields.remaining` |
| 手机能查、电脑 403 | 接口绑 IP / UA / Referer | 在抓包同一台机器、同一网络跑；保留抓包时的 headers |

## 十二、什么时候需要改代码

下面这些情况配置解决不了，需要给 `hmt/adapters/` 加一个专用 adapter：

- 请求参数里有按时间戳算的 `sign` / `token`；
- 请求体或响应体整体加密（AES/SM4 等）；
- 需要先调一个接口拿动态 nonce，再查号源；
- 号源来自 WebSocket 或需要登录后轮询长连接。

把抓包（HAR 更好）发过来，我按真实结构补一个 adapter。
