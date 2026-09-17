# 边缘端第三方许可说明

默认低延迟检测链路使用：

- YOLOX 模型与参考算法：Apache License 2.0，许可文件见
  `third_party_licenses/YOLOX-APACHE-2.0.txt`。
- ONNX Runtime：MIT License，许可文件见
  `third_party_licenses/ONNXRUNTIME-MIT.txt`。
- `ByteTrackLite` 是本项目独立编写的轻量两阶段关联实现，只采用
  ByteTrack 论文/项目公开的“高置信度首次关联，低置信度二次找回”思路，
  未复制 ByteTrack 源码。

Ultralytics 仅存在于 `legacy` 可选依赖组，不是默认安装或生产运行依赖。
如显式安装/使用该兼容后端，部署方仍需自行确认当时适用的许可条款。
