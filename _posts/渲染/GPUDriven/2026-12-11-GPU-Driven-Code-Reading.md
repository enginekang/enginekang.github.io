---
layout: post
title: "GPU-driven 植被渲染：从源码追到间接绘制"
subtitle: "Unity 2020.3 源码阅读：CPU 批次、可见列表与 HiZ"
date: 2026-12-11 00:00:00 +0800
author: "engineyk"
header-img: "img/post-bg-map.jpg"
header-mask: 0.65
permalink: /2026/12/11/gpu-driven-code-reading/
catalog: true
tags:
  - 渲染
  - Unity
  - GPU-driven
  - 植被
  - 代码阅读
---

在一份现有 Unity 植被工程中，`DrawMeshInstancedIndirect`、Compute Shader 和 HiZ 都能找到。沿着调用链继续读，真正需要回答的问题是：**谁决定画哪些实例，谁写绘制数量，顶点着色器又如何找到那些实例？**

这次阅读得到三个结论：

- 植被原有路径由 **CPU 管理 Patch、可见性、LOD 和有效实例数量**，再提交 Indirect Draw。
- 工程另有一条 **GPU 写可见 ID 与实例数量**的实现路径，但开关、数据解码、HiZ 参数和 Shader 消费之间存在需要补齐的接缝。
- 普通 Renderer 的 HiZ 使用 **GPU 计算、CPU 读回应用结果**的方式，与植被的间接绘制路径分开。

这几层的区分，决定了下一步该把精力放在数据接口、绘制调度还是剔除算法上。

> **阅读范围与证据约定**：本文基于 2026-12-11 核对的 Unity 2020.3.48f1、URP 10.8.1 工程快照，覆盖植被、剔除和相关草 Shader。`Verified` 表示源码已核对，`Inferred` 表示有条件的静态推导，`Unknown` 表示证据不足，`Baseline` 表示外部参考。本文游戏运行、Shader 编译与性能测试均为 **not-run**；静态结构结论为 **n/a**。源码中的实现、实际场景启用情况、个人交付归属分别需要证据，本文只讨论实现结构。

## 1. 先确定 GPU-driven 的判断标准

GPU Instancing 解决的是同类对象的批量绘制。Indirect Draw 则让绘制参数从 GPU 可访问的 Buffer 中取得。**参数放在哪里，与参数由谁计算，是两件需要分别核对的事。**

在 Unity 2020.3 的 `DrawMeshInstancedIndirect` 中，参数包含单实例索引数量、实例数量、起始索引、基础顶点和起始实例。该 API 不会替应用对组内每个实例继续做视锥或烘焙遮挡剔除。这是版本对应的 **Baseline**，不是对工程运行效果的证明。[Unity 2020.3 API 文档](https://docs.unity3d.com/2020.3/Documentation/ScriptReference/Graphics.DrawMeshInstancedIndirect.html)

判断一条实例渲染链是否由 GPU 驱动，可以沿四个问题追踪：

| 问题 | 需要找到的证据 |
|---|---|
| 谁选出可见实例？ | CPU 遍历，还是 GPU kernel 判断并写出 ID？ |
| 谁决定绘制数量？ | CPU `SetData` 写数量，还是 GPU 更新计数？ |
| 谁把绘制序号映射回场景对象？ | Shader 是否读取可见 ID，再索引原始实例数据？ |
| 结果怎样进入本帧绘制？ | 清零、剔除、写参数、绘制的顺序，以及深度、相机和 Buffer 的一致性 |

GPU-driven 的目标可以逐步推进。CPU 仍可以负责资源驻留、场景增删、粗粒度空间筛选和批次调度；值得迁移的是大量实例的逐帧选择及绘制参数生成。是否有收益，最后由测量回答。

## 2. 第一条路径：CPU 选择实例，GPU 批量绘制

**Verified，行为验证 not-run。** 默认的植被更新入口是 `InstancedTick`。它更新植被状态后调用 `RenderSystem.Render`，最终进入批次的 `Draw`。[证据 E01](#e01)

```mermaid
flowchart TD
    A[InstancedTick 帧更新] --> B[FoliageMagic 活动 Patch]
    B --> C[PatchEntity 可见性与 LOD]
    C --> D[RenderData 有效实例数据]
    D --> E[RenderSystem 按渲染状态合批]
    E --> F[IndirectBatch 上传纹理和参数]
    F --> G[DrawMeshInstancedIndirect]
```

### 2.1 跟随一次摄像机移动

`FoliageMagic.UpdatePatch` 先比较相机位置和旋转。相机跨入另一格时，更新活动 Patch；随后对活动 Patch 调用 `RecalculateLOD` 和 `UpdateVisible`。`PatchEntity` 使用距离选择 LOD，并在 CPU 侧对 Tier bounds 做视锥检测。这里能确认的是 Patch/Tier 级别的组织方式。[证据 E02](#e02)

LOD 还影响两类不同的数据：选择哪个 Mesh、Material，以及保留多少实例。`RenderDataIndirect.SetLODLevel` 按 LOD 累加数据区段长度，得到有效前缀。进入绘制端的并非永远是原始数组的全部内容。[证据 E03](#e03)

`PatchEntity.Apply2Render` 再根据显示状态，把 RenderData 加入、更新或移出 `RenderSystem`。后者按 Mesh、Material、SubMesh、Layer 和阴影等状态组织批次。这解释了为什么“实例很多”不等于“只能有一个 DrawCall”：渲染状态仍然划定批次边界。[证据 E04](#e04)

### 2.2 最能说明决策位置的几行代码

`IndirectBatch.UpdateBuffers` 依次完成：

1. 汇总各份 RenderData 的有效实例数。
2. 把有效前缀复制到实例纹理，并上传。
3. 在 CPU 侧设置 `m_Args[1] = m_InstanceCount`。
4. 用 `m_ArgsBuffer.SetData` 上传绘制参数。

`Draw` 在 dirty 时调用这一过程，随后清除 dirty，再发出 `DrawMeshInstancedIndirect`。[证据 E05](#e05)

因此，这条路径可以明确描述为：**CPU 组织和选择实例，GPU 从实例纹理读取数据并执行间接实例绘制。** 它已经包含空间组织、LOD、压缩实例数据和批次管理；进一步改成 GPU 选择实例时，这些已有接口仍然需要衔接。

## 3. 第二条路径：GPU 写可见列表和绘制数量

**Verified，行为验证 not-run。** `RenderSystem.AddRenderer` 中有一个切换分支：当 `FoliageAPI.useRenderingManager` 为真，并且数据类型是 `RenderDataIndirect` 时，会转入 `GPUInstanceRenderingManager`。该字段的源码初值是 `false`。[证据 E06](#e06)

进入这条路径后，适配层从实例数据生成 AABB，通过 `AddInstances` 注册 Entity。Manager 按 Mesh、Material、SubMesh、Layer 找到批次，并由 `GPUInstanceTick` 驱动更新。[证据 E07](#e07)

### 3.1 先分清三个 Buffer 的职责

| 数据 | 内容 | 写入位置 | 消费位置 |
|---|---|---|---|
| Bounds Buffer | 每个候选实例的中心和半尺寸 | CPU 组织并上传 | GPU 剔除 kernel |
| Visible ID Buffer | 紧凑列表：第几个绘制实例对应哪个原始实例 | GPU 剔除 kernel | 顶点 Shader 应读取；本快照的接通证据不足 |
| Indirect Args Buffer | Mesh 索引信息、绘制实例数等 | CPU 初始化；GPU 剔除分支增加数量 | 间接绘制命令 |

这些 Buffer 的创建、绑定与使用位置都能在源码中找到。[证据 E08](#e08)、[证据 E09](#e09)

`GPUInstanceIndirectBatch.Tick` 在 GPU 剔除开关打开时，先把实例数量置零并上传参数，然后调用 Compute Shader。kernel 对通过测试的实例执行原子累加，把取得的槽位用于写入原始实例 ID。最后 CPU 提交 Indirect Draw。[证据 E08](#e08)、[证据 E10](#e10)

这里已经出现 GPU-driven 的关键动作：**GPU 同时生成“画多少”和“画哪些”。** 不过，静态代码中存在这些动作，距离完整可运行的链路还有后文列出的接口问题。

### 3.2 数量正确，为什么仍会画错？

假设原始实例编号为 0～9，剔除后可见的是 4 和 9。GPU 写出的结果是：

```text
instanceCount = 2
visibleIDs    = [4, 9]
```

本例把起始实例设为 0。绘制的两个局部实例序号是 0 和 1；它们需要先查可见列表，再找到原始数据：

```text
绘制序号 0 → visibleIDs[0] = 4 → 原始实例 4
绘制序号 1 → visibleIDs[1] = 9 → 原始实例 9
```

如果 Shader 直接拿 0 和 1 读取原始数组，绘制数量虽是 2，画出的却是另外两个对象。这是解释接口的示例，**不是已经运行的测试结果**。

**Verified**：当前核对的 `ArkGrass.hlsl` 中，可见 ID Buffer 的声明被注释；`GetGrassWorldPosAndNormal` 直接把传入的 `instanceID` 交给 `ReadInstanceTex`。在 `Assets` 与 `Packages` 的相关源码检索中，没有找到该 Buffer 的有效顶点 Shader 消费代码。[证据 E11](#e11)

**Inferred**：若把 GPU 生成的紧凑 ID 列表接到这个 Shader，而不增加重映射，就会出现上面的实例选择错误。实际场景最终选用哪个材质和 Shader 仍是 **Unknown**，需要通过材质资产与帧捕获确认。

原子操作只保证分配槽位，不保证可见 ID 的排列顺序。后续系统应把 ID 当作身份，把列表下标当作本次绘制的位置；透明排序、历史变换和运动矢量也需要分别设计。

## 4. 更早的一处接缝：绘制位置和剔除 Bounds 必须使用同一份格式

这次最有价值的发现之一，出现在实例编码与解码之间。

**Verified**：当前 `GenerateData` 生成的一个 `Vector4` 中，`x/z` 直接保存世界 X/Z，`y` 的位域保存高度和缩放。`ArkGrass.ReadInstanceTex` 按同一布局还原位置与缩放。[证据 E12](#e12)

但 `FoliageAPI.Patch.Unpack` 按另一套布局解码：从 `y` 中取 X/Z，从 `z` 中取高度和格子索引。随后它用解码结果构造 TRS 和 AABB，并把原始实例数组直接传给新的 Manager。[证据 E13](#e13)

| 接口 | X/Z 的来源 | 与当前生成端的关系 |
|---|---|---|
| `GenerateData` | 写入 `info.x`、`info.z` | 当前编码端 |
| `ArkGrass.ReadInstanceTex` | 读取 `data.x`、`data.z` | 布局对应 |
| `FoliageAPI.Patch.Unpack` | 从 `data.y/z` 位域重建 | 布局不一致 |

**Inferred，not-run**：如果适配层接收当前生成端的数据，并使用上述草 Shader 绘制，那么剔除 Bounds 与实际绘制位置就不一致。只改变一份数据的世界 X，就能构造一个很小的验证用例：绘制端的位置随之变化，而该适配层的解码不读取 `data.x`。

在继续写 HiZ 测试前，先统一这个接口，并把 CPU 生成的包围盒画出来。否则，再精细的遮挡判断也只是在测试一个错误的位置。

## 5. 普通 Renderer 的 HiZ 是另一条链路

**Verified，行为验证 not-run。** 工程中的普通 Renderer HiZ，入口是 `HIZRenderFeature.AddRenderPasses`。在对应条件下，它设置 Context，并把 `HIZRenderPass` 加入渲染队列；Pass 的事件是 `BeforeRenderingSkybox`。[证据 E14](#e14)

这条链路可以概括为：

```text
相机深度
  → HiZ mip0 与逐级降采样
  → HIZCullingRenderers.compute
  → Visibility Buffer
  → GPU 结果读回
  → CPU 更新 CullingEntity 的可见状态
```

`HIZCullingContext.DoCulling` 从相机深度构建 mip，再调用 `HIZCullingSystem.CullRenderers`。后者绑定矩阵、HiZ、AABB 与可见性 Buffer，并提供异步及同步读回路径；CPU 最终调用 `SetCulledByHIZ` 应用结果。[证据 E15](#e15)

这证明了工程里有 **GPU 辅助遮挡剔除**。它写的是普通 Renderer 的可见状态，并不能替代前一节实例路径所需的 Visible ID 与 Indirect Args。两条链路的 kernel、结果格式和消费者都不同。

源码还提供上一帧深度模式。它与当前帧模式的调度入口不同；实际深度帧龄、相机切换和投影矩阵是否匹配，仍需运行确认。[证据 E16](#e16)

**Baseline**：Unity 6 的官方 GPU occlusion culling 使用当前帧与上一帧深度，保留任一帧测试为可见的对象。这可作为保守可见性策略的参考，不能据此认定本工程已有同样行为。官方也明确指出，遮挡不足时，剔除的额外工作会使渲染更慢。[Unity 6 GPU 遮挡剔除说明](https://docs.unity.com/en-us/engine/6000.0/manual/analysis/graphics-performance-profiling/in-urp/gpu-culling)

## 6. 状态和资源由谁维护

下面两张表记录源码中的责任边界，结构证据为 **Verified / n/a**；涉及具体退出场景的执行结果仍为 **not-run**。

### 6.1 状态所有权

| 状态 | 权威维护方与写入规则 | 读取方 | 生命周期 |
|---|---|---|---|
| 活动 Patch、相机缓存 | `FoliageMagic` 在更新时维护 | `PatchEntity` 更新流程 | 植被对象存续期间 |
| 压缩实例与有效数量 | CPU 生成，`RenderDataIndirect` 保存引用与有效前缀 | CPU 批次上传或新 Manager 适配层 | Patch 数据有效期间 |
| CPU 路径的 args | `IndirectBatch` 在 dirty 更新时填充 | Indirect Draw | 批次存续期间 |
| GPU 路径的 args 数量 | CPU 每次剔除前归零，GPU 原子累加 | Indirect Draw | 每次剔除到对应绘制 |
| 可见 ID | GPU 剔除 kernel 写入 | 应由匹配的 Shader 读取；当前接缝待补齐 | 每次剔除到对应绘制 |
| HiZ 与矩阵 | `HIZCullingContext` 组织普通 Renderer 路径 | HiZ kernel | 受相机、尺寸与帧时序约束 |

证据见 [E02](#e02)、[E03](#e03)、[E05](#e05)、[E08](#e08)、[E10](#e10)、[E15](#e15)。CPU 重置与 GPU 写入同一计数器属于有顺序要求的协议；实际运行还需确认命令顺序和资源依赖。

### 6.2 生命周期矩阵

| 对象 | 创建 / 注册 | 驱动 | 撤出 / 停止 | 释放 |
|---|---|---|---|---|
| CPU 植被批次 | `RenderSystem.AddRenderer` | `RenderSystem.Render` | 最后一份 RenderData 撤出 | `IndirectBatch.Clear` 回收纹理、Buffer，销毁克隆材质 |
| GPU 实例 Entity | `AddInstances` 注册到 batch | `GPUInstanceTick.Update` | `RemoveInstances` | 最后 Entity 移除时回收 batch |
| GPU 实例 batch 资源 | `Initialize`、`RebuildBuffer` | batch `Tick` | 从 batchList 移除 | `Cleanup` 销毁材质、Dispose args，其余资源归池 |
| 普通 Renderer 的 HiZ Buffer | `HIZCullingSystem` | RenderPass 与读回应用 | `Release` 退订事件 | `Release` 释放 Buffer |
| HiZ RenderTexture | `HIZCullingContext.Setup` | 深度生成与剔除 | 重建有释放路径；整体退出待确认 | `ReleaseRenderTextures` 存在，但 Context 的 `Release` 为空 |

证据见 [E17](#e17)、[E18](#e18)。Patch 撤出还可能经过淡出队列；准确的时机要区分立即移除和淡出完成后的移除。游戏场景卸载是否覆盖所有资源释放入口，本次为 **Unknown**。

## 7. 继续启用之前，要先处理哪些问题

以下只列与这条 GPU-driven 链直接相关的发现。每项把源码事实与后果分开，**均未进行游戏运行验证**。

| 优先级 | 已核对的事实 | 条件性后果或下一步 |
|---|---|---|
| 先接通 | `FoliageAPI` 默认关闭新 Manager；实例剔除 Manager 另有独立开关；分配 Buffer 与 Dispatch 使用的开关不同 | **Unknown**：实际启用和初始化契约。先集中核对开关、kernel 初始化及资源就绪，不能只改一个 bool。[E06](#e06)、[E08](#e08)、[E09](#e09) |
| 先接通 | 实例 Manager 的 `FrameSetup` 中，VP、HiZ、尺寸和 mip 参数绑定被注释 | **Inferred**：仅执行现有 `Culling` 的 Buffer 绑定，不足以提供遮挡测试需要的完整输入。[E09](#e09) |
| 先校正 | Bounds 解码与绘制解码不同；已读 Shader 没有可见 ID 重映射 | **Inferred**：适配路径按当前接口组合时，会测试错误位置或绘制错误实例。先核对同一实例的身份、位置和 Bounds。[E11](#e11)～[E13](#e13) |
| 先校正 | kernel 读出 AABB 后，把半尺寸覆盖成 `(1,1,1)`；投影直接除以 w | **Inferred**：大对象的保守包围保证失效；跨近裁面场景需要单独处理。另有宏行包含全角冒号，先做 Shader 编译检查。[E10](#e10) |
| 再测成本 | GPU batch 的 `dirty` 被设置后，重建结束没有清除 | **Inferred**：首次注册后，只要 batch 继续 Tick，就会重复重建和上传；无法据此宣称稳定场景只上传变化。[E19](#e19) |
| 再验生命周期 | `GPUInstanceTick.OnDisable` 清空 Instance，没有复位静态 `initialized` | **Inferred**：在同一脚本域内销毁唯一驱动器，再注册实例，初始化分支不会自动重建驱动器。应以这个具体场景验证。[E20](#e20) |

检索 `Assets`、`Packages` 下的 C#、Lua 及相关 Shader 文本时，未找到实例剔除开关 setter 的直接调用，也未找到新 Manager 初始化的直接外部调用。这个结果限定于文本检索范围；反射、外部插件和实际场景加载仍属于 **Unknown**。

另一项明确的功能边界是：GPU 实例 batch 当前提交绘制时关闭投射阴影与接收阴影。[证据 E08](#e08) 要把它扩展成完整植被渲染系统，还需设计阴影视角的候选集合，不能直接把主相机可见列表用于所有 Pass。

## 8. 下一步：先做可复核的小闭环

下面是基于上述缺口提出的**实现顺序与验收方案**，尚未实施。

### 第一步：统一实例身份与数据布局

用少量已知位置、旋转和缩放的实例，验证 CPU 编码、Shader 解码与 AABB 生成完全对应。保留稳定实例 ID，把原始数据与本帧可见列表分开；增加和删除实例后，也要检查 ID 是否仍指向正确的数据。

验收时显示实例 ID 和包围盒，固定选择编号 4、9 等非连续实例。这样可以直接发现“数量正确、对象错误”的接口问题。

### 第二步：完成单相机、单批次的 GPU 视锥剔除

先固定 Mesh 和 Material，完成数量归零、GPU 测试、可见 ID 写入、参数更新和 Shader 重映射。加入全可见、全不可见、空批次和容量边界场景。正常绘制路径不依赖 CPU 读回可见数量；调试读回单独开关。

先把这个链路跑通，再引入遮挡深度，可以减少同时变化的条件。

### 第三步：引入 GPU LOD 与多批次

在 GPU 上选择 LOD，把实例写入对应列表和计数器。每个 LOD 的 Mesh、SubMesh、Material 状态仍需与相应绘制命令对应；同时考虑距离阈值附近的抖动与渐变。

对于 Unity 6 的独立实验，可以评估 `RenderMeshIndirect`。其官方文档说明参数既可由 CPU 也可由 GPU 填写，并建议使用 `GraphicsBuffer.IndirectDrawIndexedArgs` 处理平台布局。该 API 的单次调用仍接收一个 Mesh；不能由此推导为任意 Mesh、材质都能合到一次调用中。以上属于版本对应的 **Baseline**，原工程仍是 Unity 2020.3。[Unity 6 RenderMeshIndirect 文档](https://docs.unity.com/en-us/engine/6000.0/script-reference/unityengine/graphics/rendermeshindirect)

### 第四步：接入 HiZ，并先证明保守性

明确深度来自哪个相机、哪一帧，VP 与深度采用什么约定；正确处理普通 Z 与 Reverse-Z 的归约和比较。加入贴近相机、穿越近裁面、快速转向、遮挡物移动和分辨率变化场景。

遮挡剔除应允许多画少量对象，避免把本来可见的对象错误隐藏。先观察可见性正确性，再比较节省的绘制工作是否覆盖 HiZ 构建与剔除成本。

### 第五步：接回完整渲染与资源生命周期

补齐阴影、深度、运动矢量、多相机和风动画 Bounds。对每个 Pass 明确候选集合、历史数据和剔除规则；验证场景卸载、重新进入、数据扩容及渲染尺寸变化。

稳定场景中，实例数据应能持续驻留，变化通过增量更新进入。是否真正做到这一点，要从上传字节数、Buffer 重建次数和帧捕获确认。

### 用什么数据判断值得继续

| 对照场景 | 记录什么 | 回答什么问题 |
|---|---|---|
| 全可见，逐级增加实例量 | CPU 主线程/渲染线程耗时、GPU 总耗时 | GPU 剔除本身的成本有多大？ |
| 相同内容，提高遮挡比例 | HiZ、剔除与各绘制 Pass 耗时 | 节省的绘制是否覆盖新增计算？ |
| 静止相机与快速移动相机 | 可见 ID、误剔除、帧时间分位数 | 时序和保守性是否正确？ |
| 增删实例、跨 Patch、切换场景 | 上传字节数、分配/重建次数、显存 | 数据驻留和生命周期是否成立？ |
| 目标设备持续运行 | 帧时间、温度与频率变化 | 短时收益能否持续？ |

对照时固定分辨率、画质、内容、设备和相机路径，比较 CPU 组织 + Indirect、GPU 视锥/LOD、再加 HiZ 三个阶段。本文没有这些测量结果，因此不填实例规模、耗时下降或 DrawCall 收益数字。

## 9. 快照与源码入口

本次按入口、生成端、消费端、开关与释放路径阅读，并对关键链路做了交叉核对。源工程未作修改。未取得该源码目录的版本控制提交号，因此用读取日期、引擎版本与文件 SHA-256 标识快照。

| 文件 | SHA-256 前 16 位 |
|---|---|
| `IndirectBatch.cs` | `3bddef59c2291b331` |
| `GPUInstanceIndirectBatch.cs` | `098d4c8ce8fd0e9e` |
| `HIZCulling.compute` | `121b5c7025ebbad5a` |
| `ArkGrass.hlsl` | `34f6e1b4f29d0af9` |

源码锚点以 Unity 工程的 `Packages` 为根，行号对应本次快照。它们用于持有同一份工程的读者复核，并非公开源码下载链接。若实例布局、ID 消费方式、调度入口、开关或所有权发生变化，需要重新检查相关结论。

<details markdown="1">
<summary>展开源码证据索引</summary>

<a id="e01"></a>
**E01 · 帧驱动与绘制入口**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/InstancedTick.cs:70 Tick`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/FoliageMagicManager.cs:35 Update`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/RenderSystem.cs:458 Render`

<a id="e02"></a>
**E02 · Patch、LOD 与 CPU 可见性**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/FoliageMagic.cs:163 UpdatePatch`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/PatchEntity.cs:148 RecalculateLOD`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/PatchEntity.cs:204 UpdateVisible`

<a id="e03"></a>
**E03 · 有效前缀与 LOD 资源**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/Renderer/PatchRenderData.cs:52 SetLODLevel`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/PatchEntity.cs:546 SetLODLevel`

<a id="e04"></a>
**E04 · 加入渲染与合批**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/PatchEntity.cs:627 Apply2Render`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/RenderSystem.cs:102 AddRenderer`

<a id="e05"></a>
**E05 · CPU 上传实例与绘制参数**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/IndirectBatch.cs:183 UpdateBuffers`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/IndirectBatch.cs:253 m_Args`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/IndirectBatch.cs:314 Draw`

<a id="e06"></a>
**E06 · 新路径的切换入口**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/HIZ/FoliageAPI.cs:12 useRenderingManager`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/RenderSystem.cs:225 useRenderingManager`

<a id="e07"></a>
**E07 · Entity 与批次注册**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceRenderingManager.cs:63 AddInstances`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceRenderingManager.cs:129 Tick`

<a id="e08"></a>
**E08 · GPU batch 的分配与提交**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:179 EnableHIZCulling`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:210 Tick`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:230 DrawMeshInstancedIndirect`

<a id="e09"></a>
**E09 · Compute 输入与开关**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectCullingManager.cs:46 SetEnableHIZCulling`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectCullingManager.cs:61 FrameSetup`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectCullingManager.cs:90 Culling`

<a id="e10"></a>
**E10 · 实例剔除 kernel**

- `com.pwrd.culling/Shaders/HIZCulling.compute:34 CSMain`
- `com.pwrd.culling/Shaders/HIZCulling.compute:58 extents`
- `com.pwrd.culling/Shaders/HIZCulling.compute:102 UNITY_REVERSED_Z`
- `com.pwrd.culling/Shaders/HIZCulling.compute:114 InterlockedAdd`

<a id="e11"></a>
**E11 · 可见 ID 的消费接缝**

- `com.pwrd.vw.shader/Shaders/Include/Grass/ArkGrass.hlsl:62 _VisibleInstanceIDBuffer`
- `com.pwrd.vw.shader/Shaders/Include/Grass/ArkGrass.hlsl:441 GetGrassWorldPosAndNormal`

<a id="e12"></a>
**E12 · 当前实例编码与绘制解码**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/FoliageMagic.Generate.cs:158 worldPositionX`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/FoliageMagic.Generate.cs:163 compressedY`
- `com.pwrd.vw.shader/Shaders/Include/Grass/ArkGrass.hlsl:185 ReadInstanceTex`

<a id="e13"></a>
**E13 · Bounds 适配层解码**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/HIZ/FoliageAPI.cs:28 Unpack`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/HIZ/FoliageAPI.cs:59 Add`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/HIZ/FoliageAPI.cs:97 AddInstances`

<a id="e14"></a>
**E14 · 普通 Renderer 的 Pass 入口**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZRenderFeature.cs:23 AddRenderPasses`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZRenderPass.cs:10 HIZRenderPass`

<a id="e15"></a>
**E15 · HiZ 生成、读回与结果应用**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingContext.cs:228 DoCulling`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingSystem.cs:339 CullRenderers`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingSystem.cs:390 RequestAsyncReadback`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingSystem.cs:276 ReadGPUResultSynchronouslyAndUpdateCullingEntitiesVisibility`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingSystem.cs:427 ApplyHIZResult`

<a id="e16"></a>
**E16 · 上一帧深度模式入口**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingContext.cs:29 OnBeginFrameRendering`

<a id="e17"></a>
**E17 · 植被撤出、淡出与清理**

- `com.pwrd.foliage/Scripts/Runtime/Foliage/Entity/PatchEntity.cs:697 DisposeRenderData`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/RenderSystem.cs:244 RemoveRenderer`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/RenderSystem.cs:337 UpdateFadeRenderer`
- `com.pwrd.foliage/Scripts/Runtime/Foliage/Rendering/IndirectBatch.cs:47 Clear`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:110 RemoveInstance`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:62 Cleanup`

<a id="e18"></a>
**E18 · 普通 HiZ 的资源回收**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingSystem.cs:310 Release`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingContext.cs:184 ReleaseRenderTextures`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/HIZCulling/HIZCullingContext.cs:272 Release`

<a id="e19"></a>
**E19 · dirty 标记与重复重建**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:104 AddInstance`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:125 RebuildBuffer`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceIndirectBatch.cs:212 dirty`

<a id="e20"></a>
**E20 · 驱动器初始化状态**

- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceTick.cs:14 Initialize`
- `com.pwrd.culling/Runtime/HierarchyZOcclusionCulling/IndirectDrawing/GPUInstanceTick.cs:36 OnDisable`

</details>
