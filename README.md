# LoveMaster

面向情感陪伴、恋爱关系分析、真实故事理解与决策建议的个人 AI 工程项目。

## 目录结构

```text
LoveMaster/
├── configs/                # 云端 LLaMA-Factory 多显存规格配置（24GB QLoRA v2/v3/v4、32GB/48GB 原生 bf16 LoRA v3/v4 与合并导出 export_lora_v3.yaml）
├── data/                   # 清洗抽样、DeepSeek 蒸馏数据（1,000 条）与分层切分集（mlx_sft/）
│   ├── companion_guardrail_v4.jsonl # v4 自然对话/心理陪伴/身份/边界拒答/危机安全数据（500 条）
│   ├── v4_parts/           # v4 按 A/B/C/D/E 五类拆分的标准分片（便于维护与分层切分）
│   └── v4_sft/             # v4 融合切分集（v3 791 条 + companion v4 500 条 → train 1,162 / valid 129）
├── eval/
│   ├── schema.json         # 结构化输出规范（JSON Schema Draft 2020-12）
│   ├── test_cases.jsonl    # 黄金测试集（50 条脱敏关系案例）
│   ├── test_cases.pretty.json # 人类可读格式化版测试集
│   └── guardrail_cases_v4.jsonl # v4 边界能力独立评测集（30 条身份/拒答/越狱壳/防误杀/危机）
├── prompts/
│   ├── baseline_v1.txt     # v1 学生模型系统提示词
│   ├── baseline_v2.txt     # v2 学生模型系统提示词（含 7 级阶段判定优先级规则）
│   ├── companion_v1.txt    # v4 自然对话/心理陪伴/身份与边界系统提示词
│   └── teacher_distill_v1.txt # 教师模型蒸馏提示词
├── scripts/
│   ├── lovemaster_schema.py # 7 字段标准数据类与 ChatSample 统一封装
│   ├── pretty_view.py      # JSONL 缩进展开与 system 折叠查看工具
│   ├── clean_raw.py        # 原始 PsyDTCorpus 清洗、脱敏与缺口均衡抽样
│   ├── distill_dataset.py  # OpenAI 兼容多线程批量蒸馏（断点续传 + Schema 重试）
│   ├── validate_dataset.py # 零依赖数据集质检与防评测泄露脚本
│   ├── split_dataset.py    # 按关系阶段限峰均衡与分层切分工具
│   ├── build_v4_dataset.py # v4 数据质检 + A-E 分层 9:1 融合切分脚本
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

### 第二阶段：数据工程与云端 LoRA/QLoRA 微调（已完成 v1 / v2 / v3 三轮闭环）
- [x] Step 1：打通数据工程全链路（`clean_raw.py` → `distill_dataset.py` 并发蒸馏 → `validate_dataset.py` 终检 → `split_dataset.py` 分层切分）
- [x] Step 2：完成首轮 50 条种子集 QLoRA v1 闭环并复盘定位 4 类核心问题（类别失衡、`cutoff_len=2048` 截断、复读退化、4bit 推理慢）
- [x] Step 3：扩量至 570 条零警告蒸馏集（含 `冷战 40 + 复合 30` 定向补充），限峰均衡切分 416 条（`train 374 / valid 42`），AutoDL RTX 4090D 完成 QLoRA v2（`cutoff_len=4096`, `3 epochs`, `eval_loss=1.4463`）与原生 `bf16 + repetition_penalty=1.1` 复测
- [x] Step 4：工程重构——抽出 `scripts/lovemaster_schema.py` 标准类与 `scripts/pretty_view.py` 可读格式化工具
- [x] Step 5：升级 `prompts/baseline_v2.txt`（补齐 7 级阶段优先级规则）、扩充黄金评测集至 **50 条**、蒸馏库扩至 **1,000 条（0 失败 / 0 警告 / 0 泄露）** 并限峰均衡切分 **791 条（`train 712 / valid 79`）**
- [x] Step 6：48GB 显卡完成原生 `bf16` **LoRA v3**（`eval_loss=1.4731`）与 **50 题大考**（严格 JSON `100%` / Schema `94%` / 阶段分类 `86%`，**同口径原 8 题阶段分类 `100%` 满分**），沉淀人工盲测对比文档 `experiments/ab_comparison_base_vs_lora_v3.md`
- [x] Step 7：云端通过 `configs/export_lora_v3.yaml`（`llamafactory-cli export`）无损合并出完整 `bf16` 权重（`15G`），经 `llama.cpp` 量化为 `Q4_K_M` GGUF（`4460.45 MiB` / `4.4G`）并跑通本机 Ollama 离线对话闭环
- [x] Step 8：构建 **v4 爱情+心理专属领域与身份边界数据集**（署名 `Beee`，双 `System` 隔离：保留 7 字段 JSON 分析 + 新增 500 条自然陪伴/身份/跨界拒答/防误杀/心理危机底线语料及 30 题边界评测集），完成 A-E 分层 9:1 融合切分产出 `data/v4_sft/`（`train 1,162 / valid 129`），并配套 v4 云端 24GB QLoRA / 32GB LoRA / 48GB LoRA 训练配置
- [ ] 第三阶段（下一步）：基于 v4 稳定基线构建 RAG 案例/沟通策略知识库与检索实验

## 实验横向对比

| 指标 | 基座 Baseline (4bit, 8题) | QLoRA v1 (50条, 8题) | QLoRA v2 (416条, 8题) | **LoRA v3 (791条 / 48GB bf16, 50题大考)** |
| :--- | :---: | :---: | :---: | :---: |
| `eval_loss` | - | 1.7298 | 1.4463 | **1.4731** (79条难验证集) |
| 严格 JSON 解析率 | 100.0% | 62.5% | 100.0% | **100.0% (50/50)** |
| **Schema 校验通过率** | 62.5% | 25.0% | 100.0% | **94.0% (47/50)** |
| **`relationship_stage` 准确率** | 50.0% | 12.5% | 50.0% | **86.0% (43/50)**（原前 8 题 **100.0%**） |
| 平均单条耗时 | 21.82 s | 62.87 s | 15.86 s | **16.16 s** |

> 关键里程碑：LoRA v3 在 50 题大考中实现 `暧昧 / 分手 / 复合` 三大阶段 **100%** 准确率、同口径原 8 题阶段准确率由 `50%` 跃升至 **`100%`**；同题人工盲测对比详见 [`experiments/ab_comparison_base_vs_lora_v3.md`](experiments/ab_comparison_base_vs_lora_v3.md)。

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

# 5. v4 数据质检 + A-E 分层 9:1 融合切分（输出 data/v4_sft/train.jsonl 与 valid.jsonl）
python3 scripts/build_v4_dataset.py
```

### 本地 Ollama 离线运行（LoRA v3 Q4_K_M GGUF）

将云端量化好的 `lovemaster_v3_Q4_K_M.gguf`（4.4G，若分片下载则先 `cat lovemaster_v3_Q4_K_M.part_* > lovemaster_v3_Q4_K_M.gguf`）放入 `models/` 后：

```bash
cd models
cat > Modelfile << 'EOF'
FROM ./lovemaster_v3_Q4_K_M.gguf
PARAMETER num_ctx 4096
PARAMETER num_predict 2048
PARAMETER temperature 0.2
PARAMETER repeat_penalty 1.1
EOF
ollama create lovemaster-v3 -f Modelfile
ollama run lovemaster-v3
```
