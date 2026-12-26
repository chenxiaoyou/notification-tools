# notification-tools

把个人通知推送到同一个飞书群, 只依赖 `Python 3.9+` 标准库（日报另需本机安装并授权 `lark-cli`, 并配置 OpenAI 兼容的摘要接口）.

| 任务 | 时间 | 行为 |
| --- | --- | --- |
| BYR 十大 | 每天 11:00 | 推送十大话题；前 5 名附摘要与热评（热评需 ≥5 赞），6–10 名只显示标题和回复数 |
| AIHOT 热点 5 | 每天 11:00 | 推送 [aihot.news/hot](https://aihot.news/hot) 榜单前 5 名，附事件页链接与 AI 综述摘要（取第一段） |
| 大模型厂商股价周报 | 每周六 10:00 | 汇总 Anthropic、谷歌、SpaceXAI（xAI）、智谱、MiniMax 5 家上市大模型厂商本周涨跌幅、近 4 周走势与趋势，结合本周新闻用 AI 分析涨跌原因 |
| 智谱鸡蛋 | 每周五 19:00 | 官方 X 有新的有效活动才发, 换算为北京时间 |
| Codex 重置 | 每天 10:00, 18:00 | 读取 AIHOT 的 Codex 额度重置监控（aihot.news/codex-reset），最近 24h 有新的重置事件或状态更新才发 |
| 全球热点日报 | 已关闭 | 定时推送已关闭; 仍可手动 `./run.sh hot` 推送 14 个来源的国内/海外 TOP 10 飞书卡片 |
| coding plan 日报 | 每天 12:00 | 读取「coding plan」标签下的飞书群（见 groupdigest.json，当前 5 个）过去 24 小时的消息, 调用 AI 生成中文要点, 一张卡片汇总 |
| 群关键词提醒 | 已关闭 | 原每小时关键词监控已停用（不在定时任务中，且默认 `GROUPWATCH_ENABLED=0` 不会运行）；确需时设 `GROUPWATCH_ENABLED=1` 再手动 `./run.sh groupwatch` |
| 日报健康检查 | 每天 9:30, 21:30 | 超过 25 小时没有日报成功记录、lark-cli 凭证读取失败、或授权 3 天内到期时私聊告警本人 |
| 日程提醒 | 每天 7:30, 8:00, 12:00, 13:00, 17:30, 19:00, 24:00 | 时间块开始时推送本次时段，标题、提示语、打气语和配色随机 (尽量避开上一次; Agent 和专业课另附一条随机语录, 语录随机避开最近 28 条 (约 9 天) 不重复); 24:00 提醒今日收尾、明日计划、睡觉与明天安排 |
| 洗衣服提醒 | 每周一、三、五、日 21:00 | 推送洗衣服提醒卡片，提醒把攒的衣服洗上 |

各任务独立运行, 各发各的卡片. 每天 11:00 的定时任务分别运行 `./run.sh byr` 推送 BYR 十大、`./run.sh aihot` 推送 AIHOT 热点榜前 5 名; `./run.sh daily` 可手动依次推送 BYR 十大和热点日报, 前者失败不影响后者; 也可用 `./run.sh hot` 单独运行热点日报; `./run.sh stocks --dry-run` 可预览股价周报.

运维命令: `./run.sh doctor` 自检配置、文件权限、lark-cli 凭证、定时任务与任务状态（`--network` 额外做域名 TCP 连通性检查）; `./run.sh schedule --print crontab` 从任务清单生成 crontab, `./run.sh schedule --install-cron` 写入 crontab, `./run.sh schedule --install-launchd --remove-cron` 改用 LaunchAgent（可在 cron 无法访问钥匙串时使用）。

## 配置项

    FEISHU_WEBHOOK         必填, 飞书群自定义机器人 Webhook
    FEISHU_SECRET          可选, 签名校验密钥
    X_PROXY                可选, 访问 X 的代理
    ZCODE_DAILY_REMINDER   每日提醒开关, 默认 0, 设为 1 开启
    HOT_TRANSLATE          海外标题翻译开关, 默认 1, 设为 0 关闭
    DIGEST_LLM_BASE_URL    群日报 AI 摘要接口, OpenAI 兼容的 base URL
    DIGEST_LLM_API_KEY     群日报 AI 摘要接口的 API Key
    DIGEST_LLM_MODEL       可选, 群日报摘要模型, 固定默认使用 deepseek-v4.1-flash
    LARK_CLI               可选, lark-cli 可执行文件路径, 默认查 PATH 与 ~/.local/bin
    DIGEST_GROUPS_FILE     日报群配置文件, 默认 groupdigest.json
    DIGEST_WINDOW_HOURS    可选, 日报时间窗口小时数, 默认 24
    DIGEST_ALERT_OPEN_ID   可选, 日报失败时接收私聊告警的本人 open_id
    DIGEST_PUSH_CHAT_ID    可选, 通知群 chat_id；设置后日报用「占位卡+原地更新」推送，未设则走 Webhook
    DIGEST_PUSH_AS         可选, 占位卡发送身份 user|bot，默认 user
    DIGEST_GROUP_AUTOSYNC  可选, 按标签自动核对并改写 groupdigest.json, 默认 0 关闭；设为 1 开启，或手动 groupdigest --sync-groups
    GROUPWATCH_ENABLED     可选, 群关键词提醒开关, 默认 0 停用; 设为 1 才运行
    GROUPWATCH_KEYWORDS    可选, 关键词提醒列表，逗号分隔；默认读取 groupdigest.json 的 watch_keywords
    GROUPWATCH_EXCLUDE     可选, 关键词提醒排除词，逗号分隔；默认读取 groupdigest.json 的 watch_exclude_keywords
    GROUPWATCH_SMART_MATCH 可选, 宽泛词（发布/上线/恢复）按语境匹配, 默认 1, 设为 0 关闭
    CRON_DELAY             可选, cron 统一延迟秒数, 默认 19
    LOG_MAX_BYTES          可选, 单任务日志截断阈值字节, 默认 1048576
    PYTHON                 可选, run.sh 使用的 Python 解释器路径

## 说明

- 热点日报同日只发一次, `--force` 可重发; 不保存本地报告, 不展示来源域名, 平台或热度评分.
- AIHOT 走官方只读接口 (`/api/v1/hot-topics` 与 `/api/v1/stories/<id>`), 需带 `Accept-Encoding: gzip`; 每个话题取 AI 综述第一段作摘要, 综述缺失时退回最新报道摘要, 都取不到时只显示标题.
- 大模型厂商股价周报每周六 10:00 推送: 汇总 5 家上市大模型厂商本周涨跌幅、近 4 周周涨跌与趋势标签 (如连涨 2 周), 抓取本周 Google News 中文新闻标题, 复用 `DIGEST_LLM_*` 配置调用 AI 分析涨跌原因; 不再推送每日股价. 某只标的缺少本周数据或数据陈旧时会在卡片中标注「本周数据未更新（最近 MM-DD）」而不是照常展示. 行情来自新浪 (美股) 与腾讯 (港股) 公开日 K 接口. 覆盖 Anthropic、谷歌、SpaceXAI（原 xAI，Grok / Grok Build 厂商；母公司 SpaceX 以 SPCX 上市，行情包含火箭与星链等整体业务）（美股）, 智谱、MiniMax（港股）. AI 原因分析失败时仍推送趋势, 并在卡片中注明.
- Codex 首次运行只记录基线, 不发消息.
- 每日时间块: 7:30–8:00 跑步 2km, 8:00–12:00 Agent, 12:00–13:00 午餐午休, 13:00–17:30 Agent, 17:30–19:00 晚餐晚休, 19:00–24:00 专业课, 0:00–7:00 💤; 每条提醒都会标明对应时间段.
- BYR 十大改写自 [byr-hot-feishu](https://github.com/chenxiaoyou/byr-hot-feishu).
- 定时任务通过 `run.sh --cron <任务>` 运行：统一延迟 19 秒避开飞书整点限流，输出追加到 `logs/<任务>.log`（超过 1MB 自动截断保留末尾）。任务清单集中在 `notifier/schedule.py`，crontab 与 README 时间表由它生成。
- lark-cli 默认用 macOS 钥匙串保存凭证；cron 会话有时读不到钥匙串（`keychain not initialized`）。在交互式终端执行一次 `lark-cli config keychain-downgrade` 即可让后台任务正常读取（官方支持，钥匙串原条目保留为冷备份），或改用 `./run.sh schedule --install-launchd --remove-cron`。日报/关键词提醒启动前会预检凭证并给出修复提示。
- 每个任务由统一的运行器记录最近成功/失败时间与连续失败次数（`.state.json` 的 `tasks`），连续失败 2 次会发群告警（日报与健康检查自带告警，不重复发）。
- 日报用 `lark-cli` 以用户身份读取 `groupdigest.json` 配置的群（按标签自动核对，当前 5 个），时间窗口默认 24 小时（`DIGEST_WINDOW_HOURS` 可调）；需要本机已安装 `lark-cli` 并完成用户授权（令牌失效时执行 `lark-cli auth login --recommend`）。群消息直接调消息列表接口（不再由 `lark-cli` 逐条展开话题回复），发送者姓名取自群成员列表并按 7 天缓存在 `.state.json`；每群话题回复仍按每话题 50 条、合计 500 条截断。群消息按优先级保留（公告、含链接、长内容优先），超 3.8 万字符的群会先分块压缩，输入按消息量在群间动态分配预算。送模型前用正则遮罩常见密钥与 URL 敏感参数。
- 摘要固定使用 `deepseek-v4.1-flash`，不再分维度，卡片只保留「官方公告」原文和扁平要点列表（每群 2–4 条重点），要点不标注来源信息；解析失败或漏群自动重试一次，结果按输入哈希缓存到 `.state.json`（dry-run 不写）。官方公告先按 `<at user_id="all">`、`@所有人` 或 `official_senders` 识别，再由模型写成每条 ≤140 字的详细摘要（2–3 句，保留时间/价格/额度/条件/截止时间等原文细节，最多 2 条），模型没给时用原文前两句兜底；转发消息不算公告。连续的相同短消息（非官方公告、无话题回复）会折叠为 `（×N）`。
- 单个群读取失败会在卡片中标注并私聊本人告警，全部群读取失败则不推送、只发告警；已发送的「占位卡」在失败时会被原地更新为失败提示。模型没给公告摘要时的兜底取最近 2 条官方公告。每次运行在日志里输出一行 `metrics:` JSON（抓取/压缩/缓存/模型 token 与耗时）；其中 `phases` 是互不重叠的分阶段耗时（preflight/autosync/placeholder/fetch/process/enrich_links/llm_compress/llm_summary/llm_retry/push/alert/record），`llm_calls` 带 `label`，`unaccounted_ms` = `duration_ms` 减各阶段之和。运行指标只在日志，不落库。
- 卡片顶部有跨群 3 条「今日必看」，每个群展示官方公告的简短摘要和 2–4 条重点要点（消息越多可稍多），不分维度、不显示本群焦点，也不使用折叠面板；只挑最重要内容。
- 摘要前会过滤明显广告/拉群推广、把连续重复短消息折叠为（×N），并抓取消息里链接的标题/描述供模型参考；每群按消息量动态分配输入预算。官方公告仍按原文规则抽取，标签群列表默认不再自动改写（默认自动同步关闭，避免工作区变脏）；需要时设置 `DIGEST_GROUP_AUTOSYNC=1`，或手动运行 `./run.sh groupdigest --sync-groups` 按 `feed_group_id` 核对更新并私聊告警。
- 结果缓存保留 7 天（`.state.json`），metrics 里记录 token、reasoning_tokens、list_cost 估算；`./run.sh groupdigest --check-config` 可本地自检配置；GitHub Actions 在 push 时自动跑全部单测。
- 智谱活动以 ZCode 活动页为准，以设置页实际用量为准；X 账号可改名或接口失效（FxTwitter 会返回 User not found）时 ZCode 会明确提示账号失效。Codex 不再直接读 X，改用 AIHOT 的额度重置监控接口 `/api/v1/codex-resets/recent`（需 `Accept-Encoding: gzip`，匿名只读）：按事件最新一条来源帖作去重键，事件预告/确认都会各推一次，首次运行只记基线；监控状态非 healthy 时在日志提示，仍以 Codex 设置页实际用量为准。
- 所有飞书通知在 `feishu.send_payload()` 统一按 normalize-doc 规则做排版规范化（全角转半角、中文与英文/数字及标点间距、技术词行内代码；保留 URL、HTML 标签、Markdown 标记、已有行内代码、时间 `7:30` 与 `.env` 这类点文件），`lark-cli` 发送的告警与占位/更新卡片也走同一规则；`plain_text` 标题、post/text 消息只做排版规范化不插入 Markdown 反引号；`--dry-run` 预览不做改写。
- 不要提交 `.env`; `.env`, `.state.json` 和日志已在 `.gitignore` 中忽略.
