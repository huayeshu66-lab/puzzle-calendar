# 随包字体

这两款字体供谜题日历的日期、题面和中文说明使用。它们已经转成常规字重 400 的静态 TrueType 字体，制作 PDF 时可直接嵌入，不需要下载字体、转换字体或安装到系统。

| 文件 / 字体家族 | 用途 | 文件大小 | Unicode 码位数 |
| --- | --- | ---: | ---: |
| `PuzzleCalendarSans-Regular.ttf` / PuzzleCalendarSans | 无衬线正文、数字、题面 | 2,393,292 字节 | 8,143 |
| `PuzzleCalendarSerif-Regular.ttf` / PuzzleCalendarSerif | 衬线正文、日期标题 | 3,305,748 字节 | 8,143 |

两款共 5,699,040 字节。只包含 Regular 字重；它们不是完整 Noto 字体，也不是粗体或彩色表情字体。

## 字符范围

两款均保留全部 **7,445 个 GB2312 字符，包括 6,763 个汉字**，并补充原字体支持的 ASCII、拉丁字符、中文与全角标点、货币符号、上下标、箭头、数学符号、制表符号和常用几何图形。

精确的 Unicode 范围分别保存在 `PuzzleCalendarSans-coverage.txt` 和 `PuzzleCalendarSerif-coverage.txt`；文件每行是一项码位或闭区间。原字体在额外请求范围中没有提供的字符记录在上级目录 `font-sources.json` 的 `requested_but_absent_from_source` 字段中。GB2312 字符没有缺失。

**不保证完整覆盖繁体中文、扩展区汉字、罕见姓名或 emoji，也不覆盖全部 Unicode。** 例如 `𠮷`（U+20BB7）不在这两个子集中。需要范围之外的文字时，应使用具有相应字形与使用许可的完整字体；调用程序必须检查缺字并明确报错，不应静默替换成方框。

## 来源与许可

两款分别派生自 Google Fonts 仓库的 Noto Sans SC、Noto Serif SC。固定来源版本：

`google/fonts@38f49ace70adb7c6cfa5953562eba3fd59a01cb7`

- [Noto Sans SC 原始目录](https://github.com/google/fonts/tree/38f49ace70adb7c6cfa5953562eba3fd59a01cb7/ofl/notosanssc)，许可全文：`NotoSansSC-OFL.txt`。
- [Noto Serif SC 原始目录](https://github.com/google/fonts/tree/38f49ace70adb7c6cfa5953562eba3fd59a01cb7/ofl/notoserifsc)，许可全文：`NotoSerifSC-OFL.txt`。

原始文件的固定下载地址、字节数、Git blob SHA-1 和 SHA-256，以及随包字体 SHA-256，均见 `../font-sources.json`。原始大体积变量字体不随包分发。

字体继续使用 **SIL Open Font License 1.1**；项目代码的许可不替代字体许可。修改后的家族名与 PostScript 名已改为 PuzzleCalendarSans / PuzzleCalendarSerif；保留原始版权与完整许可声明。分发字体时须一并保留相应许可文件，不应把字体文件单独作为商品出售。

## 构建方式

构建工具为 **FontTools 4.69.1**，只在维护阶段需要，运行日历不需要它。处理顺序：

1. 下载上述固定版本，核对原始字节数、Git blob SHA-1 和 SHA-256。
2. 用 FontTools 的 `subset.Subsetter` 按精确 Unicode 范围裁剪，保留布局关联字形；关闭 hinting，保留原名称表的版权与许可项目。
3. 调用 `fontTools.varLib.instancer.instantiateVariableFont(font, {"wght": 400}, inplace=True, optimize=True)`，得到静态字重 400。
4. 修改家族名、完整名、PostScript 名及相关名称项，设置 Regular / 400。保留原文件时间戳，避免每次构建因当前时间产生差异。
5. 检查完整 GB2312 覆盖、修改后的名称、文件哈希，以及没有 `fvar`、`gvar` 等可变字体表。

原始 Noto Sans SC 变量字体的默认字重为 100，Noto Serif SC 为 200。它们虽然能被本次验证使用的 ReportLab 注册，却不会因此自动成为字重 400；不能省略静态实例化步骤。

随包文件已经通过 ReportLab 4.4.9 注册与 PDF TrueType 嵌入检查、中文文本提取检查，并实际渲染检查过中文、日期、数字及常用符号。这里的验证是字体与 PDF 文件检查，不代表物理打印验证。
