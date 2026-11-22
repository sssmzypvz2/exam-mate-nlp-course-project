# 考前搭子 Exam Mate

自然语言处理课程 Project · 蔡禹彤

考前搭子从课程资料抽取知识点和页级证据，通过章节优先的澄清问题帮助学生确定授课范围，再按已确认的范围和原文证据生成练习。资料中的候选点、人工确认、章节推定和冲突保留来源记录，考试范围仍需由课程方独立确认。

[ACL 系统论文](docs/system-paper.pdf) · [期末答辩 PPT](docs/defense.pptx) · [答辩预录](docs/defense.mp4) · [对照实验与复现](evaluation/README.md) · [自制试用资料](samples/data-structures/README.md)

答辩预录使用普通话合成配音，稿件附在 PPT 备注。当前评估包含工程测试、三门自制课程的固定答复回放与 36 个试题请求槽位的小规模百炼对照。据项目组织者汇总，3 位真实用户实际操作，3 位均完成试题生成。试用只统计了这一任务终点。

课程定稿修订了首轮备用题数量判定。数据结构与数据库两项先导失败样例用同样的题量和单次超时复跑，各交付 4/4 道题。[复跑记录](evaluation/results/course-followup-summary.json)与主对照分开归档。

## 快速查看界面

需要 Node.js 24 或更高版本和 pnpm 11.25。可以通过 `npm install --global pnpm@11.25.0` 安装指定版本。

```sh
cd course-frontend
pnpm install --frozen-lockfile
pnpm dev
```

访问 [交互演示](http://127.0.0.1:5173/?demo=1)。内置示例使用浏览器本地数据，支持查看证据和回答范围问题。实际文件解析和生成试卷需要下方完整环境。

## 运行完整系统

需要 Docker 和 Docker Compose v2。在仓库根目录把 `.env.example` 复制为 `.env`，并填写一串随机、仅含英数字、下划线和连字符的 `POSTGRES_PASSWORD`。需要实际分析和出题时，在同一个文件配置以下字段。

| 配置项 | 用途 |
| --- | --- |
| `MODEL_BASE_URL`、`MODEL_API_KEY` | OpenAI 兼容模型接口地址与访问密钥，由后端使用 |
| `CHAT_MODEL` | 支持结构化工具调用的聊天模型名称，默认也用于基础出题 |
| `EMBEDDING_MODEL`、`EMBEDDING_DIMENSIONS` | 向量模型及实际输出维度，创建数据库前确定 |
| `EMBEDDING_REQUEST_DIMENSIONS` | 模型支持维度参数时填写，数值与 `EMBEDDING_DIMENSIONS` 一致 |
| `PRACTICE_BASIC_MODEL` | 可选，基础出题独立使用的模型 |

试用模式的站内应付金额为 0，实际模型请求消耗模型服务方额度。OCR 默认使用容器内的 Tesseract。可在 `.env` 中调整其他后端配置，前端只通过同源代理访问网站 API。

```sh
docker compose up --build -d
docker compose ps -a
curl http://127.0.0.1:5180/api/health
```

打开 [本地工作台](http://127.0.0.1:5180/)，注册一个测试账号并按样例资料说明操作。`init` 运行一次并成功退出，`db`、`api`、`worker`、`frontend` 保持运行。若 5180 已占用，在 `.env` 中修改 `HOST_PORT`，随后用对应端口访问。`docker compose down` 停止服务，数据库和上传资料保存在命名卷中。

## 自动测试

后端要求 Python 3.11 或更高版本。进入 `document-analyzer` 后创建并激活虚拟环境，再执行：

```sh
python -m pip install -c constraints-tested.txt -e '.[test]'
python -m pytest -q
```

完整数据库测试还需要一个**独立空白的 PostgreSQL 测试库**，安装 `vector` 扩展，并通过环境变量 `TEST_DATABASE_URL` 以 `postgresql+psycopg://...` 格式指定。未配置时依赖真实 PostgreSQL 的测试会自动跳过。测试中的模型提供方使用固定替身，便于复现状态转换和任务边界。

前端：

```sh
cd course-frontend
pnpm install --frozen-lockfile
pnpm test
pnpm build
```

## 项目结构

| 路径 | 内容 |
| --- | --- |
| `document-analyzer/app` | FastAPI、资料解析、Worker、证据与范围状态、练习生成 |
| `document-analyzer/tests` | API、状态、范围规划、命题、任务与数据库测试 |
| `course-frontend/src` | React 工作台、演示页和交互测试 |
| `samples/data-structures` | 自制教师课件、教材和补充证据 |
| `evaluation` | 课程实验数据、方法与结果 |
| `docs` | 系统论文和课程交付资料 |

基线版本在本机空白 PostgreSQL 16.15 与 pgvector 上完成初始化，API、Worker 启动检查通过。后端完整测试 812 项通过，前端 268 项通过，TypeScript 检查和生产构建通过。课程定稿在此基础上通过 190 项出题相关回归。容器编排提供独立启动入口，Docker 整套启动需要在具备 Docker 的机器上复验。

## 重新编译系统论文

进入 `docs/paper-source`，使用 TeX Live 运行以下命令。开发时使用了 [ACL 官方模板的这一版本](https://github.com/acl-org/acl-style-files/tree/d5adc823ff0f80f98c80405ca0ab66c68e684409)。

```sh
pdflatex -halt-on-error system-paper.tex
bibtex system-paper
pdflatex -halt-on-error system-paper.tex
pdflatex -halt-on-error system-paper.tex
```
