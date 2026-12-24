# HapTest 多端一致性检测与辅助修复

同一个鸿蒙应用在手机、平板和电脑上运行时，检查内容、布局和功能是否一致，并让大模型辅助修复发现的问题。本仓库是课程研究原型。

## 目录

| 目录 | 内容 |
| --- | --- |
| `HapTest-Prototype/` | 原型代码：设备采集、内容比较、布局检查、补丁校验、本机工作台和测试 |
| `experiments/` | 实验用到的构建、设备运行和核对脚本，仅供查看。`device/` 是在三端模拟器上安装、操作和复测的脚本 |
| `results/` | 论文各表对应的结果、模型补丁和迭代修复记录，见[说明](results/README.md) |
| `Joplin-hap/` | 受测的开源笔记应用，已加入两处由模型生成的功能修复 |
| `HapTest-upstream/` | HapTest 上游源码的部分快照，供接口对照和测试使用 |

## 运行

需要 Windows 和 Python 3.11。

```powershell
cd HapTest-Prototype
pip install -r requirements.txt
python -X utf8 scripts/testing_portal.py --open
```

工作台只在本机运行，地址是 <http://127.0.0.1:61880/>。把 `Joplin-hap` 文件夹压缩成 ZIP 后可以上传试用。

- 真实设备测试需要 DevEco Studio 和 API 21 的手机、平板、2 合 1 电脑模拟器，设备名称和工具路径要按自己的电脑修改。
- 调用大模型需要自己的 API Key，只在本机页面填写，会产生费用。默认地址是一个第三方兼容接口，在 `HapTest-Prototype/out/testing-portal/local-model.json` 中，可以换成自己的服务。
- HapTest 查看器需要 Node 依赖，安装方法见下面的测试部分，不用查看器可以不装。

## 测试

```powershell
cd HapTest-Prototype
npm ci --prefix .tools/haptest
python -X utf8 out/delivery-tests/run_offline.py
```

共 612 项，不启动模拟器，也不请求模型。不装 Node 依赖时，查看器启动那一项（`test_viewer_bootstrap`）会失败。没有 PowerShell 7 或符号链接权限时，相关的 10 项会跳过。再次运行前，先移走 `out/delivery-tests` 下上次生成的 `full-suite.json` 和 `full-suite.log`。

## 说明文档

- [布局检查](HapTest-Prototype/LAYOUT_CHECK_20261218.md)
- [自动迭代修复](HapTest-Prototype/REPAIR_LOOP_20261220.md)

## 目前的结果和限制

- 只在一个应用、三种 API 21 模拟器上测过，没有用实体设备。
- 两处功能缺陷的模型补丁合并后，三端 24 项功能测试全部通过。
- 自动迭代修复只跑过一次。第二次修改后工具栏正常，24 项功能测试全部通过，但复测另外发现首页笔记顺序的偶发差异，按事先写定的标准没有完成修复。
- 不包含用大模型生成应用。
- 原始截图、控件树、安装包和模型回复的原文没有放进仓库。`experiments/` 里的脚本依赖这些数据、原开发机的环境和几个没有放进来的早期脚本，不能直接运行。
- 为了去掉个人信息，本机用户目录的路径改成了通用写法，其余代码与课程交付版本相同。

## 第三方代码

- `Joplin-hap/` 来自 [Lancenas/joplin-hap](https://github.com/Lancenas/joplin-hap)，提交 `e8c4b4e4f0693a4462ca8697c5ca5cd3ed61e9b0`，许可证为 AGPL-3.0，见 `Joplin-hap/LICENSE`。本仓库中的版本有改动，见 `Joplin-hap/CHANGES.md`。
- `HapTest-upstream/` 来自 [SMAT-Lab/HapTest](https://github.com/SMAT-Lab/HapTest)，提交 `c6ccd7a418a4e14456905f57bf33d23e04730ced`，许可证为 Apache-2.0，见 `HapTest-upstream/LICENSE`。

代码借助编程助手 Codex 和 Claude Code 完成。
