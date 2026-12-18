# notification-tools

把五类个人通知推送到同一个飞书群. 只依赖 `Python 3.9+` 标准库.

| 任务 | 时间 | 行为 |
| --- | --- | --- |
| BYR 十大 | 每天 11:00 | 推送十大话题与热门回复 |
| 智谱鸡蛋 | 每周五 19:00 | 官方 X 有新的有效活动时才发, 换算为北京时间 |
| Codex 重置 | 每天 10:00, 18:00 | 官方 X 有新的重置信息时才发 |
| 全球热点日报 | 每天 12:00 | 采集 14 个公开来源, 推送国内/海外 TOP 10 飞书卡片 |
| 学习提醒 | 每天 23:00 | 提醒提交最新代码, 更新今日进度 |

任务彼此独立, 各发各的卡片.

## 快速开始

1. 在飞书群添加自定义机器人并复制 Webhook; 推荐开启签名校验.
2. 在项目根目录配置:

    cp .env.example .env
    open -e .env

   在 `.env` 中填写 `FEISHU_WEBHOOK`; 可选填写 `FEISHU_SECRET` 和 `X_PROXY`.
3. 验证:

    /usr/bin/python3 notify.py test
    ./run.sh hot --dry-run
    /usr/bin/python3 -m unittest discover -s tests -v

   其他任务也支持 `--dry-run`.
4. 定时任务: 执行 `crontab -e`, 粘贴 `crontab.example` 并修改目录路径.

## 说明

- 全球热点日报不保存本地报告, 不展示来源域名, 平台或热度评分; 卡片每行显示"序号. 标题(中文释义) · 分类", 保持单行. 同日只发一次, `--force` 可重发, `HOT_TRANSLATE=0` 可关闭翻译.
- 智谱鸡蛋仅新的有效活动才发; Codex 重置仅新的重置动态才发, 首次运行只记录基线; 学习提醒不检查 `git`, 也不自动提交.
- BYR 复用 [byr-hot-feishu](https://github.com/chenxiaoyou/byr-hot-feishu) 的脚本.

## 配置项

    FEISHU_WEBHOOK         必填, 飞书群自定义机器人 Webhook
    FEISHU_SECRET          可选, 签名校验密钥
    X_PROXY                可选, 访问 X 的代理
    ZCODE_DAILY_REMINDER   每日提醒开关, 默认 0, 设为 1 开启
    HOT_TRANSLATE          海外标题翻译开关, 默认 1, 设为 0 关闭

## 注意

- 不要提交 `.env`; `.env`, `.state.json`, 日志和 zip 已在 `.gitignore` 中忽略.
- 智谱活动以 ZCode 活动页为准; Codex 判断为关键词启发式, 以设置页实际用量为准.
