# notification-tools

把五类个人通知推送到同一个飞书群。只依赖 Python 标准库（3.9+），不需要安装第三方包。

| 任务 | 数据源 | 时间 | 行为 |
| --- | --- | --- | --- |
| BYR 十大 | bbs.byr.cn | 每天 11:00 | 十大话题 + 热门回复 |
| 智谱鸡蛋 | 官方 X：https://x.com/zcode_ai | 每周五 19:00 | 有新活动时才发，告诉你北京时间 |
| Codex 重置 | 官方 X：@thsottiaux + @OpenAI | 每天 10:00、18:00 | 有新的重置信息时才发 |
| 全球热点日报 | 公开热榜/趋势（微博、知乎、抖音、百度、头条、B站、快手、虎扑、贴吧、X趋势镜像、Google Trends、Bluesky、Hacker News、Product Hunt 等） | 每天 12:00 | 自动采集、聚合排序并推送飞书卡片（不保存本地报告、不展示热度评分） |
| 学习提醒 | 本地 | 每天 23:00 | 提醒提交最新代码、更新今日进度 |

五个任务各自独立运行、各自发送卡片，不会合并到同一张卡片里。

## 快速开始

1. 飞书新建群 -> 群设置 -> 群机器人 -> 添加自定义机器人，复制 Webhook；推荐开启签名校验。
2. 配置：

    cd /Users/chenxiaoyou/pygo/notification-tools
    cp .env.example .env
    open -e .env

   填入 FEISHU_WEBHOOK；如果开启了签名校验，再填 FEISHU_SECRET。

   X 访问：macOS 会自动读取系统代理；失败时在 .env 增加 X_PROXY=http://127.0.0.1:7890。

3. 验证：

    /usr/bin/python3 notify.py test
    ./run.sh byr --dry-run
    ./run.sh zcode --dry-run
    ./run.sh codex --dry-run
    ./run.sh remind --dry-run
    ./run.sh hot --dry-run
    /usr/bin/python3 -m unittest discover -s tests -v

4. 定时任务需要自己添加（项目不会自动修改 crontab）：

    crontab -e

   粘贴 crontab.example 里的五行；如果项目路径不同，改一下 cd 后面的目录。保存后用 crontab -l 检查。

## 行为说明

### 智谱鸡蛋

- 直接读取官方 X https://x.com/zcode_ai 的最近推文，解析 Claim / Use 时间并换算成北京时间。
- 每周五 19:00 检查；只有检测到新的、仍在有效期内的活动才发消息，没有鸡蛋不发。
- 每日 300M（GLM-5.3-Flash）日常卡自 2026-11-23 起已停发，只是旧推文没删；程序按推文 ID 忽略了那条旧帖。
- ZCODE_DAILY_REMINDER 默认 0；如果官方以后恢复“每天”活动，设为 1 可开启每日提醒。
- 已结束、已提醒过的推文会跳过或去重。

### Codex 重置

- 直接读取 @thsottiaux 和 @OpenAI 的最近推文，只筛选 reset / 重置相关动态。
- 每天 10:00、18:00 检查；只有出现新的重置相关推文才发消息，没有重置信息时不发。
- 第一次运行只静默记录当前动态作为基线，不发消息。
- 注意：X 未登录页面只返回最近几条推文，Tibo 发推频繁，每天两次巡检可能漏掉被新推文挤下去的重置公告；要更稳可增加巡检频率或接 X API。

### 全球热点日报

- 每天 12:00 抓取公开热榜与趋势（建议午休前推送：覆盖上午新增热点，也避开 11:00 的 BYR 推送）：微博、知乎（60s 第三方镜像）、抖音、百度、今日头条、哔哩哔哩、快手、虎扑、贴吧、X 趋势镜像（getdaytrends）、Google Trends、Bluesky、Hacker News、Product Hunt。当前无法稳定访问的平台（Reddit、小红书、微信公众号及微信指数、TikTok、YouTube、Instagram、Facebook、Threads）不再在任务中请求。
- 自动做标题相似度平均链接聚合（TF-IDF 余弦 + 中文单字/双字与最长公共子串，带防链式误合并与“同模板换主体”防护）、带词边界的规则分类；排序综合平台位次、3 日历史增长、按地区归一的加权跨平台传播、用户参与和影响力，并对同分类、同主平台数量设上限（X 最多 2 条）；对“AI与科技”分类给予 5% 的轻微评分倾斜，排序分数不在推送中展示。
- 不生成、不保存本地报告文件；直接把「国内/海外 TOP 10」发到飞书群（卡片被拒时回退纯文本）；卡片不显示速览、热度评分和底部平台说明。卡片 JSON 超过 28KB 预检时直接走文本回退。
- 卡片每行显示“序号 + 标题（中文释义） · 分类”，不显示来源域名或平台；卡片保持飞书默认宽度（600px），通过完整展示标题与中文释义填充横向空间；按可见宽度控制单行（ASCII=1、中文/全角=2，最多 80 单位），分类始终保留在行尾。卡片链接只允许 http/https，优先匹配代表标题来源并跳过重复 URL；中文标题超长安全截断并补齐括号，英文标题放得下时保留原文、放不下时优先显示中文释义。
- 每天只推送一次：.state.json 的 hotdaily 段记录 last_sent_date、最近 4 次快照（history，含当天）、翻译缓存以及最近一次来源状态；同日重复运行会跳过；--force 可手动重发。增长速度对比最多 3 天历史快照并给连续在榜加成（满 3 天 +0.10）；--force 同日重发不会把今天旧快照当作昨日基线；首次运行没有历史序列，用平台标签、聚合条目数与跨平台数作代理。
- 自动版只汇总公开榜单标题、位次等，不抓取正文与评论区，也不做人工事实核验；飞书卡片顶部不再有“今日速览”，也不显示热度评分。
- 海外标题不直接依赖逐词机翻：优先使用内置常见话题释义、体育对阵缩写+上下文（如 eng vs sa + Test → 英格兰 vs 南非·板球测试赛）、Google Trends 新闻标题/URL slug 与 Bluesky 描述；其余自然语言标题 best-effort 调用 Google Translate 非官方接口（sl=auto，限流时回退 MyMemory），短小难懂的趋势词优先用翻译后的上下文作为中文释义。X 来源未收录的 #标签只标注“X 美国趋势话题”，不强行机翻（其他来源的 #标签仍尝试翻译）；没有可用中文时标注“中文释义暂缺”。只翻译实际展示的 10 条，连续 3 条失败会熔断本轮剩余翻译，翻译缓存采用 LRU 淘汰。可在 .env 设置 HOT_TRANSLATE=0 关闭翻译。可用 ./run.sh hot --dry-run 预览（不发送、不写状态、不保存文件）；加 --force 可忽略当日已播报去重强制重发。

### BYR 十大 / 学习提醒

- BYR：复用 https://github.com/chenxiaoyou/byr-hot-feishu 的脚本（notifier/byr_hot.py），每天 11:00 推送。
- 学习提醒：每天 23:00，只提醒“提交最新代码 / 更新今日进度”，不检查 git，也不会自动提交。

## 目录

    notify.py          命令行入口
    notifier/          任务实现、飞书、X 解析、状态、byr_hot.py、globalhot.py
    tests/             离线回归测试（不访问网络、不读写 .state.json）
    run.sh             cron 包装脚本
    crontab.example    定时任务示例
    .env.example       配置模板

## 配置项

    FEISHU_WEBHOOK         必填，飞书群自定义机器人 Webhook
    FEISHU_SECRET          可选，开启签名校验时填写
    X_PROXY                可选，访问 X 的代理
    ZCODE_DAILY_REMINDER   每日 3 亿提醒，默认 0（关闭）
    HOT_TRANSLATE          全球热点日报英文标题机翻，默认 1（开启）

## 注意

- 不要把 .env 提交到 GitHub；.env、.state.json、日志、.DS_Store 和 zip 已在 .gitignore 中忽略。
- 智谱活动规则以 ZCode 客户端活动页为准；Codex 判断是关键词启发式，仅供参考，以 Codex 设置页实际用量为准。
