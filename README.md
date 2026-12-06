# 遥测台

面向 STM32、STC 等开发板的 Windows 串口和网络调试台。支持实时波形、FFT、串口终端、参数下发、CSV 回放和固件烧录。

## 快速开始

需要 Windows、带 Tk 的 64 位 Python 3.12、PowerShell 和 Git。在仓库根目录执行。

```powershell
pwsh -File ./source/run.ps1 -Action Install
./source/Telemetry-Monitor.cmd
```

首次使用可选「演示 → 开始演示」。也可在串口栏手动输入 `loop://`，发送文本并追加换行。

## 接入设备

- **串口与网络**支持串口、TCP 客户端与服务端、UDP。串口可设波特率、校验和流控。
- **采样**支持 FireWater 文本帧，例如 `telemetry:1500,1470,32.5` 后接换行。JustFloat 使用小端 float32 数组加 `00 00 80 7F` 尾标。RawData 可直接看字节。
- **调参与波形**可设置通道名称、倍率和偏置，保存布局或记录 CSV。使用 FFT 时填写下位机采样周期，避免将串口分包的接收时间当成采样时间。
- **烧录**支持 stcgal 的 STC UART ISP 与部分 STM32F1/F4 的 AN3155 协议。先确认芯片型号、固件地址和擦除范围。STM32 擦除页或扇区时，同一擦除区内的旧数据也会被擦除。

## 验证

```powershell
pwsh -File ./source/run.ps1 -Action Verify
```

测试覆盖串口回环、TCP/UDP、图像帧、FFT、XCOM 应答和模拟烧录流程。实体开发板的型号与实际烧录结果需单独验收。日志、依赖缓存和采集输出在 `work/vofa-monitor/`。
