# 跨助手运行与可选 Skill 导入

“发一句话就开始制作”的通用方式，是让能读写本地文件、执行命令的助手下载完整 GitHub 仓库，读说明并运行项目。**项目执行不需要先安装到全局 skills 目录。** 原生 Skill 导入只是方便日后调用的另一条入口。

## 作为普通项目执行

可以向具备本地执行能力的助手提出这样的请求，把仓库地址替换为实际地址：

> 请把这个 GitHub 项目下载到桌面的新文件夹：<GitHub 仓库地址>。先读 README 和 puzzle-calendar/SKILL.md，按说明准备环境，再为我制作 2027 年 7 月 1 日的 A5 数独日历，把可打印 PDF 和答案保存在新的输出文件夹，并检查结果。

助手应下载完整项目，保留 `puzzle-calendar` 内的脚本、资源与配套运行时。在仓库根目录使用 Python 3.11 或更新版本运行：

```bash
python puzzle-calendar/scripts/quickstart.py --date 2027-07-01 --types sudoku:9 --output <new-folder>
```

`<new-folder>` 是待替换的新输出路径，不是原样输入的命令参数；路径含空格时应加引号。`python` 应指向当前系统可用的 Python 3.11+，有些系统使用 `python3`。

这个入口负责在隔离的虚拟环境中准备 Python 依赖和中文字体，再调用项目自带的运行器。首次准备依赖需要相应网络访问。完成后应核对实际生成的日历与答案；环境检查通过、命令退出成功和页面验收是不同结果。

## 各客户端的能力与验证状态

以下依据官方文档核对于 2026-12-02。“文档支持”表示平台具备相关机制，**不代表本项目已在该客户端完成端到端实测**。

| 客户端 | 官方文档支持的能力 | 本项目使用建议与状态 |
| --- | --- | --- |
| Codex | Skill 可包含指令、资源和可执行脚本，支持本地发现及按任务调用。[官方说明](https://learn.chatgpt.com/docs/build-skills) | 可在项目工作区读取说明、运行通用入口；也可按当前客户端机制安装 Skill。待本项目客户端实测。 |
| WorkBuddy 桌面版 | 支持本地文件与 Shell 命令执行；支持上传本地 Skill 包。[本地执行说明](https://www.codebuddy.cn/docs/workbuddy/Wechat-Guide)、[Skill 说明](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market) | 优先作为普通项目执行；需要长期调用时使用客户端提供的上传入口。待本项目客户端实测。 |
| Qoder IDE / CLI | 官方提供 GitHub Skill 安装方式；CLI 可读取 Skill 并运行随附脚本。[IDE 说明](https://docs.qoder.com/extensions/skills)、[CLI 说明](https://docs.qoder.com/cli/Skills) | 可作为普通项目执行，也可使用当前版本的原生 Skill 安装机制。待本项目客户端实测。 |
| 豆包电脑版 / 豆包工作 | 豆包开放平台有 Skill 接入和电脑版 CLI 扩展机制；CLI 扩展可调用电脑上的命令行工具。[扩展说明](https://open.doubao.com/document)、[Skill 接入说明](https://open.doubao.com/document/doubao-developer-guide/skill-integration-guide) | 先确认当前客户端实际提供本地文件、命令执行或相应扩展能力；官方扩展机制本身不能证明任意 GitHub 项目都可直接执行。待本项目客户端实测。 |

普通豆包聊天窗口不承诺具有本地执行能力；仅能阅读仓库或生成文字的对话环境，不能据此认定能在用户电脑上制作 PDF。

## 可选：安装为原生 Skill

需要经常调用时，再让助手按当前客户端的官方机制导入完整 Skill。安装位置由客户端决定，不要求用户把同一目录复制到所有助手的固定路径。

WorkBuddy 官方目前将“对话安装”限定为技能市场中的 Skill，因此这里不承诺一句话即可把任意 GitHub 仓库注册为原生 Skill。其他客户端的导入格式与限制也以对应官方文档为准。

无论是否导入，生成日历仍需要项目资源、可用的 Python 环境和实际执行能力；导入成功不等于依赖与运行验证已经完成。
