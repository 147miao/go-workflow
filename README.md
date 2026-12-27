# Go Workflow 0.1.1

面向 Linux 本机 Codex CLI 和 Go 单模块的实验性插件。适用于来源可信的仓库。提交需求时给出代码位置和工作提示，结束时在离线临时层里运行 Go 测试。插件没有额外的模型或网络服务，保留 Codex 的模型、推理等级和原有工具。普通启动 Codex 且未设置 GO_WORKFLOW_ROOT 时钩子不会运行工作流。

## 先验收一个项目

解压到要长期保留的目录。需要 Linux、Bash、/usr/bin/python3（建议 3.11 以上）、支持 --tmp-overlay 的 /usr/bin/bwrap、Go 工具链以及已缓存的依赖。如果本机 SDK 或模块目录不在默认位置，请设置绝对路径 GO_BIN 与 GOMODCACHE。运行本地验收无需安装插件，也不会发起模型请求。

```bash
launcher=/absolute/path/to/go-workflow/go-codex
cd /absolute/path/to/project
"$launcher" --verify
```

用可信的外部测试文件检验具体需求。文件保存在模块之外，只读挂入隔离副本，不能与目标包中的 zz_go_workflow_contract_test.go 同名文件冲突。环境变量 GO_WORKFLOW_PACKAGE 默认为模块根目录，可选已有子包目录，例如 cmp/cmpopts。用例文件采用常规的 `func TestXxx(t *testing.T)` 声明，声明行顶格书写，文件名以 _test.go 结尾，大小不超过 1 MiB。建议用 gofmt 格式化，不带构建标签。只提供一个文件。脚本用正则提取测试名，复杂注释、非标准声明、特殊命名等可能需要改写。

```bash
export GO_WORKFLOW_CONTRACT=/absolute/path/outside/project/acceptance_test.go
export GO_WORKFLOW_PACKAGE=.
"$launcher" --verify
```

|退出码|含义|调度器处理|
|---|---|---|
|0|全库测试成功，显式指定的用例均在目标包通过|再检查任务要求的其他验收项|
|1|识别到测试或编译失败|若尚未重试，可安排一次修复|
|2|无法完成验收、条件缺失、用例未执行或跳过|保留现场，检查环境与用例|

标准输出返回含 status 和 evidence 的 JSON。仅在退出码为 0 且 status 为 pass 时认定这一步成功。超时、信号退出、缺失或无法解析的结果一律保留现场。没有指定用例时，成功仅表示 `go test -count=1 ./...` 成功，可能存在没有测试的包。示例 [registry_test.go](examples/registry_test.go) 专门针对本次 Gin 路由校验任务的转义冒号反例，使用了新增 API，不能用于普通 Gin 仓库。

## 用于开发任务

1. 阅读 [两个钩子](plugins/go-workflow/hooks/hooks.json) 和 [代码](plugins/go-workflow/hooks/workflow.py)。需要支持本地市场、插件和钩子的 Codex。原实验目录能自动找到本机 codex-v7、Go SDK 和模块缓存，其他位置可用 CODEX_V7 指定 Codex 绝对路径。验证环境是 codex-cli 0.181.0-alpha.23 和 Go 1.27.4。
2. 用 `"$launcher" --install` 安装。此命令会写入当前 CODEX_HOME 配置与插件缓存，请保留解压目录作为本地市场源。请勿与同名市场或已安装的旧版同时使用。更新前先按下文卸载旧版。
3. 在目标 go.mod 所在目录运行 `"$launcher" --check` 确认路径，用 `"$launcher"` 进入交互式 Codex。首次打开 /hooks，检查并信任这个插件的 UserPromptSubmit 和 Stop。更新后需重新审查。如果要使用外部用例，启动前先导出上面的环境变量。只在本次任务中使用时，可以在命令前临时赋值。
4. 提交开发任务。启动器也可以转发 exec 或 app-server 参数。每个服务进程的工作目录限一个 worktree 的模块根目录。完成后在已集成的工作区用 `"$launcher" --verify` 再做判定，必要时另跑竞态和业务验收。若结束钩子已要求返工，调度器不要再发起第二轮自动修复。
5. 改回直接运行 Codex 可停用工作流。清除外部用例设置可运行 `unset GO_WORKFLOW_CONTRACT GO_WORKFLOW_PACKAGE`。用安装时的 CLI 和用户配置依次运行 `codex plugin remove go-workflow@go-local` 和 `codex plugin marketplace remove go-local` 可卸载。

## 范围与限制

- 提交钩子给模型提供可能相关的 Go 声明位置和执行提示，扫描源码上限 6 MiB，最多给出 18 条文件名、符号名与行号。它不把源码片段作为钩子指令发送。Codex 本身仍使用用户配置的推理服务。匹配只供参考。
- 结束时根据 Go 文件和模块文件的大小、修改时间、路径判断改动。跳过隐藏目录、vendor、testdata、dist、node_modules。超过 8000 个文件时按需要复验处理。非 Go 资源改动和保留原时间戳、大小的改动可能漏检。独立 --verify 每次都会运行，不依赖改动检测。
- 发现改动后，Bubblewrap 启动临时可写层，依赖和 SDK 只读，禁用外部网络，允许本地回环。测试可见挂入的仓库、模块缓存和工具链。模型和测试代码可能看到验收用例路径或内容，不要在项目或用例中放入秘密。只在可信项目上使用。钩子编译缓存位于 PLUGIN_DATA，独立命令使用 XDG_CACHE_HOME 或 ~/.cache 下的 codex-go-workflow。
- 明确的测试或编译错误仅回传测试名和代码位置，并给同一会话一次继续修复的机会。再次失败时提示保留现场。环境缺失、测试超过 138 秒或无法判断时提示未验收。模型答复有可能先于钩子生成，必须检查退出状态。
- 默认全量命令针对单模块，忽略 go.work，禁用依赖下载，模块只读。它不覆盖外部服务、多模块集成、全部竞态和未写入用例的业务条件。检测到未执行或跳过的外部用例，验收会返回非零。
- 六项任务的计时对照使用 0.1.0。0.1.1 增加可选外部用例和 --verify。没有证据保证任意仓库都能提速或全部任务一次成功。

[Codex 钩子说明](https://learn.chatgpt.com/docs/hooks) · [插件打包说明](https://developers.openai.com/plugins/build/plugins)
