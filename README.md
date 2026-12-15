# notification-tools

把四类个人通知推送到同一个飞书群。只依赖 Python 标准库（3.9+），不需要安装第三方包。

| 任务 | 数据源 | 时间 | 行为 |
| --- | --- | --- | --- |
| BYR 十大 | bbs.byr.cn | 每天 11:00 | 十大话题 + 热门回复 |
| 智谱鸡蛋 | 官方 X：https://x.com/zcode_ai | 每天 10:00、18:00 | 有新活动时才发，告诉你北京时间 |
| Codex 重置 | 官方 X：@thsottiaux + @OpenAI | 每天 10:00、18:00 | 有新的重置信息时才发 |
| 学习提醒 | 本地 | 每天 23:00 | 提醒提交最新代码、更新今日进度 |

四个任务各自独立运行、各自发送卡片，不会合并到同一张卡片里。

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

4. 定时任务需要自己添加（项目不会自动修改 crontab）：

    crontab -e

   粘贴 crontab.example 里的四行；如果项目路径不同，改一下 cd 后面的目录。保存后用 crontab -l 检查。

## 行为说明

### 智谱鸡蛋

- 直接读取官方 X https://x.com/zcode_ai 的最近推文，解析 Claim / Use 时间并换算成北京时间。
- 每天 10:00、18:00 检查；只有检测到新的、仍在有效期内的活动才发消息，没有鸡蛋不发。
- 每日 300M（GLM-5.3-Flash）日常卡自 2026-11-23 起已停发，只是旧推文没删；程序按推文 ID 忽略了那条旧帖。
- ZCODE_DAILY_REMINDER 默认 0；如果官方以后恢复“每天”活动，设为 1 可开启每日提醒。
- 已结束、已提醒过的推文会跳过或去重。

### Codex 重置

- 直接读取 @thsottiaux 和 @OpenAI 的最近推文，只筛选 reset / 重置相关动态。
- 每天 10:00、18:00 检查；只有出现新的重置相关推文才发消息，没有重置信息时不发。
- 第一次运行只静默记录当前动态作为基线，不发消息。
- 注意：X 未登录页面只返回最近几条推文，Tibo 发推频繁，每天两次巡检可能漏掉被新推文挤下去的重置公告；要更稳可增加巡检频率或接 X API。

### BYR 十大 / 学习提醒

- BYR：复用 https://github.com/chenxiaoyou/byr-hot-feishu 的脚本（notifier/byr_hot.py），每天 11:00 推送。
- 学习提醒：每天 23:00，只提醒“提交最新代码 / 更新今日进度”，不检查 git，也不会自动提交。

## 目录

    notify.py          命令行入口
    notifier/          任务实现、飞书、X 解析、状态、byr_hot.py
    run.sh             cron 包装脚本
    crontab.example    定时任务示例
    .env.example       配置模板

## 配置项

    FEISHU_WEBHOOK         必填，飞书群自定义机器人 Webhook
    FEISHU_SECRET          可选，开启签名校验时填写
    X_PROXY                可选，访问 X 的代理
    ZCODE_DAILY_REMINDER   每日 3 亿提醒，默认 0（关闭）

## 注意

- 不要把 .env 提交到 GitHub；.env、.state.json、日志、.DS_Store 和 zip 已在 .gitignore 中忽略。
- 智谱活动规则以 ZCode 客户端活动页为准；Codex 判断是关键词启发式，仅供参考，以 Codex 设置页实际用量为准。
