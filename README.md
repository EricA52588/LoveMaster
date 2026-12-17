# LoveMaster

面向情感陪伴、恋爱关系分析、真实故事理解与决策建议的个人 AI 工程项目。

## 目录结构

```text
LoveMaster/
├── eval/
│   ├── schema.json         # 结构化输出规范（JSON Schema Draft 2020-12）
│   └── test_cases.jsonl    # 黄金测试集（脱敏关系案例）
├── prompts/
│   └── baseline_v1.txt     # Baseline 系统提示词
├── scripts/                # 评测与数据处理脚本
├── experiments/            # 每次实验的参数、输出与对比记录
├── .gitignore
└── README.md
```

## 第一阶段推进清单（评测基准与 Baseline）

- [x] Step 1：初始化项目目录骨架与结构化输出规范 `eval/schema.json`
- [x] Step 2：编写首批黄金测试集 `eval/test_cases.jsonl` 与 `prompts/baseline_v1.txt`
- [x] Step 3：跑通本地 MLX / OpenAI 兼容协议 Baseline 评测脚本，统计 JSON 合法率与字段完整度，并记录首份实验报告

## 快速开始（MLX）

`scripts/run_baseline.py` 采用标准 OpenAI `/v1/chat/completions` 协议，默认对接本地 `mlx_lm.server`，同时兼容 Ollama (`/v1`)、LM Studio、vLLM 与云端 API。

```bash
# 1. 创建虚拟环境并安装 mlx-lm
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 启动本地 MLX 推理服务（首次会自动拉取模型）
mlx_lm.server --model mlx-community/Qwen2.5-7B-Instruct-4bit --port 8080

# 3. 另开终端运行 Baseline 评测
python3 scripts/run_baseline.py --mode prompt
```
