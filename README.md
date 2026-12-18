# notification-tools

把五类个人通知推送到同一个飞书群. 只依赖 `Python 3.9+` 标准库, 无需安装第三方包.

| 任务 | 数据源 | 时间 | 行为 |
| --- | --- | --- | --- |
| BYR 十大 | bbs.byr.cn | 每天 11:00 | 十大话题 + 热门回复 |
| 智谱鸡蛋 | 官方 X: https://x.com/zcode_ai | 每周五 19:00 | 有新活动时才发, 换算为北京时间 |
| Codex 重置 | 官方 X: @thsottiaux, @OpenAI | 每天 10:00, 18:00 | 有新的重置信息时才发 |
| 全球热点日报 | 微博, 知乎, 抖音, 百度, 今日头条, 哔哩哔哩, 快手, 虎扑, 贴吧, X 趋势镜像, Google Trends, Bluesky, Hacker News, Product Hunt | 每天 12:00 | 采集聚合排序后推送飞书卡片, 不保存本地报告, 不展示热度评分 |
| 学习提醒 | 本地 | 每天 23:00 | 提醒提交最新代码, 更新今日进度 |

五个任务各自独立运行, 各自发送卡片, 不会合并到同一张卡片里.

## 快速开始

1. 飞书群: 群设置 -> 群机器人 -> 添加自定义机器人, 复制 Webhook; 推荐开启签名校验.
2. 配置:

    cd /Users/chenxiaoyou/pygo/notification-tools
    cp .env.example .env
    open -e .env

   填入 `FEISHU_WEBHOOK`; 开启签名校验时填写 `FEISHU_SECRET`. 访问 X 需要代理时在 `.env` 中设置 `X_PROXY`, 例如 `http://127.0.0.1:7890`.
3. 验证:

    /usr/bin/python3 notify.py test
    ./run.sh byr --dry-run
    ./run.sh zcode --dry-run
    ./run.sh codex --dry-run
    ./run.sh remind --dry-run
    ./run.sh hot --dry-run
    /usr/bin/python3 -m unittest discover -s tests -v

4. 定时任务: 执行 `crontab -e`, 粘贴 `crontab.example` 中的五行并按需修改目录, 再用 `crontab -l` 检查.

## 行为说明

- 智谱鸡蛋: 读取官方 X 最近推文, 解析 Claim / Use 时间并换算为北京时间. 每周五 19:00 检查, 仅有新的有效活动才发送; 已结束或已提醒的推文会跳过. 每日 300M 的 `GLM-5.3-Flash` 活动自 2026-11-23 起已停发, 旧帖会被忽略. `ZCODE_DAILY_REMINDER=1` 可开启每日提醒, 默认 `0`.
- Codex 重置: 读取 @thsottiaux 和 @OpenAI 的最近推文, 仅筛选 reset / 重置相关动态. 每天 10:00, 18:00 检查, 出现新的重置信息才发送; 首次运行只静默记录基线. 未登录的 X 页面只返回最近几条推文, 发帖频繁时可能漏掉公告.
- 全球热点日报: 每天 12:00 采集 14 个公开来源, 聚合排序后推送国内/海外 TOP 10 飞书卡片; 不保存本地报告, 不展示来源域名, 平台或热度评分. 卡片每行显示"序号. 标题(中文释义) · 分类", 保持单行; 海外标题结合上下文和内置释义翻译. 同日重复运行会跳过, `--force` 可强制重发; 在 `.env` 设置 `HOT_TRANSLATE=0` 可关闭翻译. Reddit, 小红书, 微信, TikTok, YouTube, Instagram, Facebook, Threads 等无法稳定访问的平台不再请求.
- BYR / 学习提醒: BYR 复用 [byr-hot-feishu](https://github.com/chenxiaoyou/byr-hot-feishu) 的脚本, 每天 11:00 推送; 学习提醒每天 23:00 只提醒提交代码和更新进度, 不检查 `git`, 也不会自动提交.

## 目录

    notify.py          命令行入口
    notifier/          任务实现, 飞书, 状态与采集器
    tests/             离线回归测试
    run.sh             cron 包装脚本
    crontab.example    定时任务示例
    .env.example       配置模板

## 配置项

    FEISHU_WEBHOOK         必填, 飞书群自定义机器人 Webhook
    FEISHU_SECRET          可选, 开启签名校验时填写
    X_PROXY                可选, 访问 X 的代理
    ZCODE_DAILY_REMINDER   每日 3 亿提醒, 默认 0, 设为 1 开启
    HOT_TRANSLATE          海外标题翻译, 默认 1, 设为 0 关闭

## 注意

- 不要提交 `.env`; `.env`, `.state.json`, 日志, `.DS_Store` 和 zip 已在 `.gitignore` 中忽略.
- 智谱活动规则以 ZCode 活动页为准; Codex 判断为关键词启发式, 以 Codex 设置页实际用量为准.
