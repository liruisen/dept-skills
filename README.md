# dept-skills

部门 skill 仓库。skill 是一个装着 `SKILL.md` 的文件夹，遵循 [Agent Skills](https://agentskills.io) 开放标准——装进 `~/.agents/skills` 共享目录后，Codex、ZCode、Cursor 等工具都能识别；Claude Code 走软链。

## 目录

| skill | 用途 |
| --- | --- |
| commit-msg | 按项目规范生成 Git 提交信息 |
| release-note | 两段式发版说明：交测试明细 + 审批留档简报 |
| [tech-doc-style-chinese](https://github.com/Fenng/tech-doc-style-chinese) | 克制、准确、可扫读的中文技术写作风格 |
| netlify-publish | 静态页面一键发布到 Netlify，一句话出公开链接 |
| [archify](https://github.com/tt-a1i/archify) | 架构图/流程图/时序图生成可交互 HTML，支持导出 |
| [storage-analyzer](https://github.com/KKKKhazix/khazix-skills) | 只读扫描磁盘占用，三级分类出交互式清理报告，本地网页一键清理 |
| sketch-to-ui | 读 .sketch 设计稿（不用装 Sketch）：出图层树、预览图、图标，对项目主题，认组件，按现有组件拼页面 |

> tech-doc-style-chinese 来自 [Fenng/tech-doc-style-chinese](https://github.com/Fenng/tech-doc-style-chinese)（作者 Fenng）；archify 来自 [tt-a1i/archify](https://github.com/tt-a1i/archify)（v3.2.0，MIT）。第三方 skill 固定版本引入，升级走 MR；storage-analyzer 来自 [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills)（MIT，已做安全审计）。

## 安装（选一种）

**任何环境（推荐）**

```sh
git clone https://github.com/liruisen/dept-skills && cd dept-skills && ./install.sh
```

更新：`git pull && ./install.sh`

> **Windows**：在仓库目录用 PowerShell 运行 `.\install.ps1`（Git Bash 跑 `./install.sh` 也可以）。两者行为一致；软链在未开开发者模式的 Windows 上自动降级为 Junction 或复制，更新时重跑脚本即可。

**Node 环境**

```sh
npx skills add https://github.com/liruisen/dept-skills
npx skills update
```

**客户端**

Claude Code（命令）：

```
/plugin marketplace add liruisen/dept-skills
```

ZCode / Codex / WorkBuddy（界面）：在各自客户端的「插件市场」里添加本仓库地址 `https://github.com/liruisen/dept-skills`，之后在界面里安装更新（auto-update 默认关闭）。

**最省事**：把仓库链接发给你的 Agent，说「把这个仓库的 skill 装上」，授权它自己处理。

## 上架一个 skill

1. 在 `skills/` 下加一个目录：`skills/<name>/SKILL.md`
2. `.claude-plugin/marketplace.json` 的 `plugins` 数组添一行（可选，只服务客户端用户）
3. 提 MR，审查通过后合并——**合并即上架，即发版**，全组 `git pull && ./install.sh` 即可拿到

命名用小写连字符（如 `commit-msg`），与目录名一致。

## 约定

- 第三方 skill 固定版本引入，升级同样走 MR
- 改 skill = 改文件 + MR，历史即审计记录
