# wt-map

零依赖 Python CLI：列出一个仓库的全部 git worktree，看分支、是否有未提交改动、相对上游的超前/落后，以及检出是否已经过期。全部在本机完成，只调用本地 `git`，不上传任何内容。

## 做什么

并行写代码、开多个 agent、或给功能分支单独 `git worktree add` 之后，工作树很容易散落在不同目录：有的还脏着，有的停在游离 HEAD，有的目录已经删了但还没 prune，有的几个月没提交。`wt-map` 把 `git worktree list` 补上状态，变成一页摘要，也可以放进脚本或 CI。

它会：

- 读取 `git worktree list --porcelain`，列出主工作树和所有附加工作树
- 显示分支或游离 HEAD、短 SHA、最近一次提交的相对时间
- 统计已暂存、未暂存、未跟踪和冲突路径，标记 dirty
- 有上游时给出 ahead / behind；没有则标 `no-upstream`
- 标记 locked、prunable、磁盘上已缺失的目录
- 默认把 HEAD 提交超过 14 天的工作树标为 stale（可用 `--stale-days` 调整，`0` 表示关闭）
- 同一分支被检出到多个工作树时给出警告
- 支持 `--json` 和 `--fail-on`；默认只要扫描成功就以状态码 0 退出

## 要求

- Python 3.8+（只需标准库）
- 本机已安装 `git`（需要支持 `git worktree`，Git 2.5+）

## 怎么安装 / 打开

克隆后直接运行，无需安装依赖：

```bash
git clone https://github.com/temptation2017/wt-map.git
cd wt-map
python3 wt_map.py --help
```

也可以拷贝 `wt_map.py` 到 `PATH` 里的目录，并改名为 `wt-map`：

```bash
chmod +x wt_map.py
cp wt_map.py ~/.local/bin/wt-map
```

## 怎么用

在任意一个工作树或仓库目录里运行：

```bash
python3 wt_map.py                     # 扫描当前仓库的全部 worktree
python3 wt_map.py path/to/repo
python3 wt_map.py --json path/to/repo
python3 wt_map.py --stale-days 7 path/to/repo
python3 wt_map.py --fail-on dirty,stale,prunable path/to/repo
```

`--fail-on` 可多选，逗号分隔：

| 值 | 何时失败（退出码 1） |
| --- | --- |
| `dirty` | 存在未提交改动（暂存、未暂存、未跟踪或冲突） |
| `stale` | 存在 HEAD 提交早于 `--stale-days` 的工作树 |
| `detached` | 存在游离 HEAD |
| `prunable` | 存在可清理或目录已缺失的工作树 |
| `locked` | 存在被锁定的工作树 |
| `diverged` | 相对上游 ahead 或 behind |
| `ahead` / `behind` | 只匹配其中一个方向 |
| `conflict` | 存在未合并路径 |
| `no-upstream` | 有分支但没有设置上游 |

路径不存在、不是 git 仓库，或本机找不到 `git` 时，退出码为 2。

本工具只报告状态，不会执行 `git worktree prune`、`remove` 或清理未提交改动。

## 示例

下面是一份虚构的 Acme 仓库盘点（店名、分支和路径都是编造的样例，不是真实项目）。把这段保存为 `examples/sample-output.txt` 只是为了对照格式：

```
Found 5 worktrees · repo /home/dev/src/acme

PATH         BRANCH         HEAD     WHEN     DIRTY          UPSTREAM            FLAGS
-----------  -------------  -------  -------  -------------  ------------------  -------------------------
acme         main           a1b2c3d  2h ago   clean          origin/main (even)  main
acme-login   feature/login  b2c3d4e  30m ago  1 untracked    origin/main (+2)    dirty,ahead
acme-review  (detached)     c3d4e5f  3d ago   clean          -                   detached
acme-old     chore/docs     d4e5f6a  6mo ago  clean          none                stale,no-upstream
acme-gone    tmp/spike      e5f6a7b  -        -              -                   missing,prunable

Warnings:
- acme-login is dirty (1 untracked)
- acme-login is ahead 2 of origin/main
- acme-review is detached at c3d4e5f
- acme-old last commit was 6mo ago (threshold 14d)
- acme-old has no upstream
- acme-gone is missing on disk (prunable)
```

在一个真实仓库里运行后，表格列与上面相同；路径在能区分时会显示目录名，否则显示完整路径。

## 限制与后续可改进点

- 依赖本机 `git`，不解析 `.git/worktrees` 目录来绕过 git
- 不读取每个工作树的 stash、子模块状态或未跟踪目录内部的文件个数细节（未跟踪只计 `git status` 的条目）
- 过期只按 HEAD 提交时间判断，不看工作树目录的文件修改时间
- 不会自动 prune 或删除工作树
- 路径很长时表格会变宽；需要机器可读结果时用 `--json`
- 可改进：按脏/过期排序、显示每个工作树占用的磁盘、对照远程已删除的分支、给出可复制的 `git worktree remove` 建议（仍默认只打印、不执行）

## 开发

```bash
python3 test_wt_map.py -v
```

测试会在临时目录里创建虚构的 Acme 仓库和附加工作树，不会触碰你的真实项目。

## License

MIT，见 [LICENSE](LICENSE)。
