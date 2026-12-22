# 改动说明

本目录来自 [Lancenas/joplin-hap](https://github.com/Lancenas/joplin-hap) 的提交 `e8c4b4e4f0693a4462ca8697c5ca5cd3ed61e9b0`，仍按 AGPL-3.0 发布。为了测试，在 2026 年 10 月至 12 月改动了以下四个文件，其余文件与该提交相同。

| 文件 | 改动 |
| --- | --- |
| `AppScope/app.json5` | 换成测试专用的应用标识，避免覆盖原应用 |
| `build-profile.json5` | SDK 版本改为本机可用的 API 21 |
| `entry/src/main/ets/pages/NoteSearch.ets` | 返回搜索页时重新查询，避免显示旧结果（DeepSeek 生成的补丁） |
| `entry/src/main/ets/pages/Index.ets` | 在回收站中新建笔记时归入根目录（DeepSeek 生成的补丁） |

这是测试用的版本，不是上游的正式发布。
