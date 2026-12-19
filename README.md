# LoveMaster

面向情感陪伴、恋爱关系分析、真实故事理解与决策建议的个人 AI 工程项目。

## 目录结构

```text
LoveMaster/
├── configs/                # 云端 LLaMA-Factory 多显存规格配置（24GB QLoRA v2/v3 & 48GB 原生 bf16 LoRA v3）
├── data/                   # 清洗抽样、DeepSeek 蒸馏数据（1,000 条）与分层切分集（mlx_sft/）
├── eval/
│   ├── schema.json         # 结构化输出规范（JSON Schema Draft 2020-12）
│   ├── test_cases.jsonl    # 黄金测试集（50 条脱敏关系案例）
│   └── test_cases.pretty.json # 人类可读格式化版测试集
├── prompts/
│   ├── baseline_v1.txt     # v1 学生模型系统提示词
│   ├── baseline_v2.txt     # v2 学生模型系统提示词（含 7 级阶段判定优先级规则）
│   └── teacher_distill_v1.txt # 教师模型蒸馏提示词
├── scripts/
│   ├── lovemaster_schema.py # 7 字段标准数据类与 ChatSample 统一封装
│   ├── pretty_view.py      # JSONL 缩进展开与 system 折叠查看工具
│   ├── clean_raw.py        # 原始 PsyDTCorpus 清洗、脱敏与缺口均衡抽样
│   ├── distill_dataset.py  # OpenAI 兼容多线程批量蒸馏（断点续传 + Schema 重试）
│   ├── validate_dataset.py # 零依赖数据集质检与防评测泄露脚本
│   ├── split_dataset.py    # 按关系阶段限峰均衡与分层切分工具
│   └── run_baseline.py     # 零依赖 OpenAI 兼容评测脚本（支持 repetition_penalty）
├── experiments/            # 各轮评测报告、明细与 Loss 曲线图
├── .gitignore
└── README.md
```

## 阶段推进清单

### 第一阶段：评测基准与 Baseline（已完成）
- [x] Step 1：初始化项目目录骨架与 7 字段结构化输出规范 `eval/schema.json`
- [x] Step 2：编写首批 8 条黄金测试集 `eval/test_cases.jsonl` 与 `prompts/baseline_v1.txt`
- [x] Step 3：跑通本地 MLX（`Qwen2.5-7B-Instruct-4bit`）Baseline 评测脚本并沉淀首份报告

### 第二阶段：数据工程与云端 QLoRA 微调（已完成 v1 / v2 两轮闭环）
- [x] Step 1：打通数据工程全链路（`clean_raw.py` → `distill_dataset.py` 并发蒸馏 → `validate_dataset.py` 终检 → `split_dataset.py` 分层切分）
- [x] Step 2：完成首轮 50 条种子集 QLoRA v1 闭环并复盘定位 4 类核心问题（类别失衡、`cutoff_len=2048` 截断、复读退化、4bit 推理慢）
- [x] Step 3：扩量至 570 条零警告蒸馏集（含 `冷战 40 + 复合 30` 定向补充），限峰均衡切分 416 条（`train 374 / valid 42`），AutoDL RTX 4090D 完成 QLoRA v2（`cutoff_len=4096`, `3 epochs`, `eval_loss=1.4463`）与原生 `bf16 + repetition_penalty=1.1` 复测
- [x] Step 4：工程重构——抽出 `scripts/lovemaster_schema.py` 标准类与 `scripts/pretty_view.py` 可读格式化工具
- [x] Step 5：升级 `prompts/baseline_v2.txt`（补齐 7 级阶段优先级规则）、扩充黄金评测集至 **50 条**、蒸馏库扩至 **1,000 条（0 失败 / 0 警告 / 0 泄露）** 并限峰均衡切分 **791 条（`train 712 / valid 79`）**
- [ ] Step 6（下一步）：云端 AutoDL RTX 4090D 跑 **QLoRA v3** 与 50 题原生 `bf16` 大考，验证 `relationship_stage` 准确率突破 `85%+`，之后推进第三阶段 RAG 实验

## 实验横向对比（8 条黄金测试集）

| 指标 | 基座 Baseline (4bit) | QLoRA v1 (50条 / 5ep) | **QLoRA v2 (416条均衡 / 3ep / bf16)** |
| :--- | :---: | :---: | :---: |
| `eval_loss` | - | 1.7298 | **1.4463** |
| 严格 JSON 解析率 | 100.0% | 62.5% | **100.0% (8/8)** |
| **Schema 校验通过率** | 62.5% | 25.0% | **100.0% (8/8)** |
| `relationship_stage` 准确率 | 50.0% | 12.5% | 50.0% (4/8) |
| 平均单条耗时 | 21.82 s | 62.87 s | **15.86 s** |

> 关键突破：QLoRA v2 彻底根治了复读死循环、Schema 违规、长文本主语混淆与 4bit 推理过慢问题；剩余 4 条阶段偏差均源于“背景关系（恋爱/分手）vs 当前核心冲突（冷战/现实冲突/复合）”优先级未在 `baseline_v1.txt` 中明确，列为下一轮首要优化项。

## 快速开始（MLX 本地推理与常用工具）

`scripts/run_baseline.py` 采用标准 OpenAI `/v1/chat/completions` 协议，默认对接本地 `mlx_lm.server`，同时兼容 Ollama (`/v1`)、LM Studio、vLLM 与 LLaMA-Factory API。

```bash
# 1. 创建虚拟环境并安装 mlx-lm
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 启动本地 MLX 推理服务（必须带 --max-tokens 2048 防止长 JSON 截断）
HF_HUB_OFFLINE=1 mlx_lm.server --model mlx-community/Qwen2.5-7B-Instruct-4bit --port 8080 --max-tokens 2048

# 3. 另开终端运行评测（支持 --repetition-penalty 1.1）
python3 scripts/run_baseline.py --mode prompt --repetition-penalty 1.1 --max-tokens 2048

# 4. 人类可读格式化查看任意 JSONL（自动解包嵌套 JSON 并折叠重复 system）
python3 scripts/pretty_view.py data/mlx_sft/train.jsonl --index 0
```
