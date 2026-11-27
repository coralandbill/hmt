# 号源监听

给一个公众号、日期、科室，定时查**有没有号、号在哪个时段**，有就推送到微信。

**只监听，不抢号**：不提交订单、不锁号、不占号、不绕验证码。

![界面](docs/ui.png)

## 直接打开

在项目根目录运行 **`./.venv/bin/hmt web --open`**（或安装后 `hmt web --open`）。

它会做三件事：启动本地服务 → 自动打开浏览器界面 → 之后所有操作都在界面里点，
不用敲命令。

> 第一次打开如果 macOS 提示“无法验证开发者”，右键点 app → 打开 → 再点“打开”。
> 这是本地自己生成的应用，没有签名。

界面里可以：

- 勾选医院、选院区/科室、选**开始/结束日期**（日期范围含首尾，最长 31 天）
- 可选**指定医生**、**挂号费区间**（不填就是所有医生/不限价格）
- 每家医院有**专家号开关**：打开查专家/特需/主任号，关闭只查普通/专科
- 配置微信通知并发送测试消息
- 粘贴一次抓包 cURL，自动接入真实号源
- 开始 / 停止监听、立即查询
- 看当前可约号源和运行日志

## 第一次使用

1. 运行 `hmt web --open`，浏览器会打开界面。
2. 在「监听设置」里确认医院、科室、日期，点「保存设置」。
3. 在「微信通知」里选 ServerChan 或 PushPlus，扫码拿 key 填进去，点「发送测试消息」。
4. 两个医院都已经接好了；只有登录态过期时，才需要重新粘贴 cURL 更新。
5. 回到顶部点「开始监听」。之后有号就会推微信。

两家医院的号源接口都要微信登录态，没有匿名公开接口。新华的登录态和接口已经配好，
现在只差你在「微信通知」里填一个 key。具体见 [docs/capture.md](docs/capture.md)。

### 抓包三步

1. 电脑装 [Proxyman](https://proxyman.io)（或 Charles），手机连同一 Wi-Fi 并设置代理，装证书；
2. 微信打开公众号 → 预约挂号 → 选科室和日期，让号源列表显示出来；
3. 在 Proxyman 里找到那条返回号源的请求 → 右键 **Copy → Copy as cURL** → 粘贴到界面里。

工具会自动识别请求里的日期、科室参数，并猜出响应里的号源数组和字段。

## 两家医院

| | 上海新华医院 | 复旦大学附属儿科医院 |
|---|---|---|
| 公众号 | 上海新华医院 | 复旦大学附属儿科医院 |
| 入口 | 门诊住院 → 门诊预约 | 门诊服务 → 预约挂号 |
| 号源形态 | 公众号内 H5（`xinhua.51tingyi.com/home/index`） | 公众号内 H5（`h5.wdjky.com`，健康云 / 小布医生 2.0） |
| 放号时间 | 每周二、周四 18:30，可约 21 天 | 每日 20:00，可约 28 天（以页面实际为准） |
| 院区 | 杨浦院区、奉贤院区（界面里选） | — |
| 接入状态 | 已接入，可监听 | 已接入，支持自助预约 / 当日挂号 |

当前 `config.yaml` 里配的是：新华医院 / **杨浦院区** / **儿呼吸内科**，日期以界面为准
（11-28 当时 0 条；12-04 有号）。两个医院都已启用。
新华两个院区的科室代码不一样（比如儿呼吸内科：杨浦 `12004000`，奉贤 `2051`），
界面选院区后会自动加载对应科室，不需要你记代码；其他科室也可以直接在下拉框里选。
在界面里随时改。

## 当前状态（2026-11-25）

- **新华**：已接入真实接口（专用 adapter `xinhua`），科室 `儿呼吸内科`（代码 `12004000`），
  盯 `2026-11-28`（写这段时的日期）。11-28 目前 **0 条**：当天只有「特需专家」上午的
  特需门诊，状态是“约满”；12-04 有号。一旦有人退号/加号，程序会推送。
- **复旦儿科**：已接入真实接口（adapter `fudan_erke`），科室 `呼吸综合科`（代码 `1110504`），
  自助预约，`2026-12-04 ~ 12-11`，指定医生 `张晓波`。张晓波 12-11 的号目前全满（余 0），
  所以查出来是 0 条；换成其他医生或清空医生会看到可约时段。
- 复旦支持「自助预约 / 当日挂号」两种类型；当日挂号一般只查当天。
- 复旦全科室有 31 位医生，不指定医生时会逐个查，比较慢且容易触发限流；
  建议在「医生」里指定一位。
- 程序现在是**停止**状态，配好微信通知后点「开始监听」即可。

### 新华专用适配器

新华的 `/common/api` 返回的是 `{t, d}` 加密包。程序带上了站点自己的 `xh_crypto.js`，
通过 Node 解密后再读结构化排班（医生、日期、上午/下午/夜间、门诊类型、余号、状态），
所以不需要你手动对字段。

- 需要 Node.js。本机 nvm 里已有，程序会自动找到；Finder 启动也不会丢 PATH。
- 登录态靠 Cookie，程序每 2 分钟轮询会一直续着；如果停太久过期了，重新抓一次 cURL
  粘贴到「接入真实号源」即可，会更新 Cookie 而不会破坏适配器。

## 工作原理

```
hmt web --open ──> 本地界面（127.0.0.1）
                    │
                    ├─> 监听线程 ──> adapter ──> 医院 H5 API
                    │                  │
                    │                  └─ profiles/<name>.yaml（URL / Cookie / 字段映射）
                    ├─> state.db（去重、余号变多、失败重试）
                    └─> notify（ServerChan / PushPlus / 企业微信 / macOS）
```

- 平时 2 分钟查一次；放号时刻（18:30 / 20:00）前后自动加密到 15 秒；
- 新号、余号变多、约满后再放号，分别触发提醒；
- 同一条号源两次提醒至少间隔 30 分钟；
- 推送失败下一轮自动重试，不会因为一次网络抖动漏掉。

## 微信通知

三种都行，界面里选：

1. **ServerChan**：<https://sct.ftqq.com> 微信扫码 → 复制 SendKey → 贴进界面；
2. **PushPlus**：<https://www.pushplus.plus> 微信扫码 → 复制 token → 贴进界面；
3. **企业微信机器人**：群 → 添加机器人 → 复制 Webhook → 贴进界面。

只想先验证查询是否正常，可以选「只在后台日志」。

## 命令行（可选）

界面是主入口，命令行留给调试和自动化：

```bash
source .venv/bin/activate

hmt check                 # 查一次，不推送
hmt watch                 # 常驻监听（Ctrl-C 停）
hmt watch --once --dry-run
hmt depts --hospital xinhua
hmt import-curl --hospital xinhua --file req.txt
hmt probe --hospital xinhua --save
hmt test-notify
hmt status
hmt web --open            # 直接起界面
```

## 配置

界面保存后的 `config.yaml`：

```yaml
poll:
  interval_seconds: 120        # 平时 2 分钟一次
  burst_interval_seconds: 15   # 放号前后 15 秒一次
  burst_window_minutes: 10
  burst_times: ["18:30", "20:00"]
  active_hours: ["07:00", "23:30"]

notify:
  channel: serverchan          # stdout / serverchan / pushplus / wecom / macos
  repeat_minutes: 30
  serverchan_sendkey: "${SERVERCHAN_SENDKEY}"

targets:
  - hospital: 上海新华医院
    enabled: true
    hospital_code: xinhua
    adapter: xinhua             # 新华专用；mock 是演示数据
    profile: xinhua
    campus: 杨浦院区
    department: 儿呼吸内科
    dept_id: "12004000"
    date_start: "2026-11-28"
    date_end: "2026-12-04"
    doctor: ""                  # 不填=所有医生
    include_expert: true        # 关掉只查普通/专科，不查专家/特需
    price_min: 0                # 0=不限
    price_max: 0
```

`${VAR}` 会从环境变量展开，密钥可以不写进文件。

日期用 `date_start` / `date_end` 表示范围，**含首尾**，最多 31 天；旧的 `dates: ["..."]`
单日写法仍然兼容。`include_expert` 控制专家号：打开时专家/特需/主任/副主任/高级都会查，
关闭后只保留普通/专科。`doctor` 填医生姓名（新华界面里是下拉选择），`price_min` / `price_max`
按挂号费过滤，0 或留空表示不限。

> 新华和复旦的适配器都需要 Node.js（用来跑 SM2/RSA 加解密）。程序会依次找 PATH、
> `~/.nvm`、`/opt/homebrew/bin`、`/usr/local/bin`；也可以用 `HMT_NODE` 指定。

如果接口要的日期不是 `2026-12-01` 这种格式，profile 里可以用
`{{date:slash}}`（2026/12/01）、`{{date:compact}}`（20261201）、
`{{date:cn}}`（2026年12月1日）或 `{{date:ms}}`（毫秒时间戳）。
导入时会自动识别抓包里的格式。

## 边界与风险

- 只发查询请求，不碰下单/锁号接口；
- 默认 2 分钟一次、放号窗口 15 秒，不建议再快；高频会被 WAF/风控盯上；
- 不破解签名、不绕验证码、不 hook 微信客户端；
- 如果接口带动态签名/加密，通用 adapter 接不了，需要单独写代码（见 docs/capture.md）；
- `profiles/*.yaml` 里是你的登录态，已在 `.gitignore` 排除，别外传；
- 号源数据属于医院/平台，低频自用查询风险较低，但违反平台协议导致账号/IP
  受限仍有可能，建议用独立网络、别拿主账号试。

## 目录

```
hmt web --open        直接启动
hmt/
  web.py              本地界面服务 + 后台监听线程
  webui/index.html    界面
  cli.py              命令行
  poller.py           轮询、去重、放号窗口
  state.py            SQLite 状态
  notify.py           微信/企业微信/macOS 推送
  capture.py          cURL/HAR 解析、字段猜测
  adapters/           医院接口适配
docs/capture.md       抓包教程
profiles/             登录态 + 字段映射
tests/                单测
```

## 开发

首次准备环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

测试：

```bash
python3 -m unittest discover -s tests -v
```
