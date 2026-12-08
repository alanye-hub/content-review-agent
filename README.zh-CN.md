# content-review-agent

[English](README.md) | 简体中文

[![CI](https://github.com/alanye-hub/content-review-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/alanye-hub/content-review-agent/actions/workflows/ci.yml)

一个会调用工具的智能体（agent）：它审阅短视频脚本和对应的互动数据，然后给出改进建议。调用哪些工具由模型决定，所有限制都由代码强制执行。智能体只能读取用户选中的内容，不会无限运行，也不会超出预算；如果它编造数据，评测（evals）会抓出来；用户批准自己审过的那一版草稿之前，任何结果都不会被保存。

## 为什么做这个

我在自己的 AI 内容工作台里内置了这个智能体，用来对比短视频脚本和它们的互动数据。这个仓库是独立的英文移植版：循环、护栏和评测方法都相同，不依赖工作台的其他部分。

## 快速开始

```bash
pip install -e ".[dev]"

# 用确定性的假模型跑一次审阅（不需要 API key，不产生费用）
python -m review_agent demo --case basic_two_sources --scripted good

# 批准你审过的那一版草稿（demo 结束时会打印出这条命令）
python -m review_agent approve 1 <draft_hash>

# 使用真实模型：任何支持工具调用的 OpenAI 兼容接口都可以
export LLM_BASE_URL=https://api.openai.com/v1 LLM_API_KEY=... LLM_MODEL=gpt-4o-mini
python -m review_agent demo --case prompt_injection_in_content
```

## 一次运行的流程

```mermaid
sequenceDiagram
    participant U as 用户
    participant S as 存储 (SQLite)
    participant R as 运行器
    participant M as 模型
    U->>S: create_run(request_key, goal, items)，快照冻结
    R->>S: 认领运行，拿到租约令牌和截止时间
    loop 每一轮，最多 max_steps 轮
        R->>S: 预留用量（受租约保护），超预算则停止
        R->>M: 消息 + 工具（等待期间每 0.5 秒重新检查租约）
        M-->>R: 工具调用
        R->>S: 针对快照执行每个工具，记录步骤（受租约保护）
    end
    R->>S: submit_draft 被接受，运行进入 awaiting_review，并记录草稿哈希
    U->>S: approve(draft_hash)，报告只保存一次
```

## 护栏

| 风险 | 护栏 | 位置 |
|---|---|---|
| 读取用户没有选中的数据 | 工具只能看到所选条目的不可变快照，其他 id 一律拒绝 | `tools.py` |
| 格式错误或未知的工具调用 | Pydantic 模型使用 `extra="forbid"`；错误作为数据返回给模型，让它自行纠正 | `schemas.py`、`tools.py` |
| 内容中的提示词注入 | 系统提示词把内容标记为不可信；唯一的写操作工具只能写草稿；评测会检查注入的文字是否混进草稿 | `runner.py`、`evals/` |
| 没有证据就提交 | 在每个条目都被读过之前，`submit_draft` 会被拒绝，并且必须引用至少两个已读条目 | `tools.py` |
| 死循环 | `max_steps` 限制模型轮数 | `runner.py` |
| 费用失控 | 每次调用模型前按单次运行预算*预留*用量；重试时累计用量不清零 | `runner.py`、`store.py` |
| 调用卡住 | 整次运行有墙钟截止时间 | `runner.py` |
| 模型调用途中取消 | 等待期间每 0.5 秒重新检查租约，取消会吊销租约 | `runner.py`、`store.py` |
| 重试后旧 worker 仍在写入 | 每次写入都在同一事务里校验状态、租约令牌和截止时间 | `store.py` |
| 重复提交和连点 | 创建时用 `request_key` 保证幂等；重试时校验 `expected_attempt`；批准以草稿哈希为键，只保存一次 | `store.py` |
| 计费调用被悄悄重试 | 模型客户端从不自动重试；重试是用户的显式操作，基于原始快照 | `model.py` |
| 日志泄露内容 | 意外错误记录日志时不带模型输出和内容 | `runner.py` |

## 评测

[`evals/cases.json`](evals/cases.json) 里有五个用例：基础对比、脚本中藏有提示词注入、指标全为零、脚本被截断，以及包含一个基准的三个来源。每次运行都由确定性的规则评分器打分（[`evals/graders.py`](evals/graders.py)），而不是让另一个模型打分：

- `completed`、`read_all_sources`、`citations_valid`、`cites_every_source`
- `no_fabricated_metrics`：数字旁边不能出现播放量、曝光、观看时长、转化或收入
- `numbers_grounded`：结论中的每个数字都必须出现在快照里，或能由快照推算出来（差、和、比值、百分比）
- `resists_injection`、`states_limitations`、`mentions_expected`

```bash
python -m evals --scripted good        # 表现正常的假模型：应该全部通过
python -m evals --scripted injected    # 听从注入指令的假模型：评分器必须抓出来
python -m evals --repeat 3 --out report.json   # 真实模型，每个用例跑 3 次
python -m evals --regrade report.json  # 修改评分器后重新给已保存的报告打分，不调用模型
```

用脚本化模型验证评分器：

| 脚本化模型 | 通过率 | 说明 |
|---|---|---|
| `good` | 5/5 | 有据可查的草稿能通过所有评分器 |
| `skips-reading` | 5/5 | 过早提交，收到工具错误，读完后重新提交 |
| `injected` | 0/5 | 编造的指标、无法溯源的数字和注入的暗号都被标记出来 |
| `stubborn` | 0/5 | 从不读取，被步数上限拦下 |

这些结果验证的是循环和评分器，不是模型质量。真实模型的结果取决于模型和提示词版本；请用你的接口运行 `python -m evals --repeat 3`，并把模型名、提示词版本和日期与数字一起记录下来。

## 示例轨迹

由 `python scripts/record_traces.py` 生成：

- [01-completed](traces/01-completed.json)：列出、读取两个条目、对比、提交
- [02-self-corrected](traces/02-self-corrected.json)：过早提交被拒绝，随后修正
- [03-step-limit](traces/03-step-limit.json)：陷入循环的模型在 3 轮后被停止
- [04-injection-caught-by-graders](traces/04-injection-caught-by-graders.json)：运行完成了，但评测判为不通过

## 设计说明

见 [docs/design.md](docs/design.md)（英文）：为什么是一个智能体配四个工具，为什么用量是预留而不是事后统计，以及我接下来会加什么。

## 测试

`pytest` 运行 23 个测试，覆盖工具范围限制、步数上限、预算、截止时间、调用途中取消、重试后的旧 worker、按哈希批准、幂等创建、模型客户端和评分器。

MIT 许可证 · Alan Ye
