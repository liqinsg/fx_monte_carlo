# MC Alignment：判断当前市场是否符合 Monte Carlo 模型假设

**文档类型：** 研究设计提案（Research Proposal）  
**版本：** 0.1  
**日期：** 2026-11-24  
**状态：** DRAFT — 仅供研究与审议；未授权修改生产代码、交易决策或风险参数

---

## 1. 研究目的

本研究讨论如何判断**当前市场的实际运行方式，是否仍与 Monte Carlo（MC）模型所描述的统计环境相符**。

MC 不应只被理解为方向预测或价格目标生成器。它还可以提供一个概率分布基准，用于观察：

- 当前收益与价格偏移是否异常；
- 实际波动率是否偏离模拟分布；
- 市场结构是否发生变化；
- 实际行情路径在模拟路径分布中的位置；
- MC 对未来分布的描述是否持续得到样本外数据支持。

本研究的重点不是制造一个简单的 GO / NO-GO 开关，而是建立一套**可验证、可审计、不会把统计异常直接误当成交易信号**的 MC Alignment 诊断框架。

## 2. 核心原则

1. **概率分布不是方向承诺。** MC 给出的是在特定假设下的可能结果分布，不保证价格必须走向某个目标。
2. **统计匹配不等于交易优势。** 当前行情落在 MC 的高密度区域，只能说明它没有明显偏离模型分布，不能单独证明存在正期望交易机会。
3. **统计偏离不等于模型必然失效。** 尾部事件可能是真实但低概率的事件；必须结合持续性、结构变化和数据质量判断。
4. **诊断与执行分离。** Alignment 状态不得直接授权开仓、平仓、扩大止损或改变仓位。
5. **先定义、再测量、后验证。** 阈值、窗口、分位数和判定规则都必须有数据依据；未经验证的经验数字不得直接成为生产参数。
6. **不允许自欺。** 必须保留预测时点、预测分布、后续真实结果和模型版本，避免事后重算造成前视偏差。

## 3. MC Alignment 总体架构

建议将 MC Alignment 分成四个互相独立、可分别验证的层次。

```mermaid
flowchart TD
    A[MC Simulation Output] --> B[L1 Distribution Alignment]
    A --> C[L2 Regime Alignment]
    A --> D[L3 Multi-Timeframe Alignment]
    A --> E[L4 Predictive Validity]
    F[Live Market Observations] --> B
    F --> C
    F --> D
    G[Out-of-Sample Outcomes] --> E
    B --> H[Alignment Diagnostic]
    C --> H
    D --> H
    E --> H
    H --> I[ALIGNED]
    H --> J[DEGRADED]
    H --> K[MISALIGNED]
    H --> L[UNVERIFIED]
    H -. no direct execution authority .-> M[Strategy / Risk / Execution remain separate]
```

### L1 — Distribution Alignment（分布匹配）

回答：**实际市场变化是否仍处于 MC 所描述的概率分布范围内？**

研究项目：

- 实际收益相对于预测收益分布的位置；
- 实际价格偏移相对于预测区间的位置；
- 实际波动率相对于 MC 波动率分布的位置；
- 连续超出预测区间的频率和持续时间；
- 上行与下行尾部是否存在不对称偏离。

建议记录的统计量：

| 指标 | 含义 | 注意事项 |
|---|---|---|
| Return percentile | 实际收益在预测收益分布中的分位位置 | 必须匹配预测 horizon |
| Realized volatility percentile | 实际波动率在 MC 波动率分布中的分位位置 | 实现波动率算法需固定 |
| Coverage rate | 真实结果落入预测区间的比例 | 应按滚动样本外窗口计算 |
| Tail exceedance rate | 真实结果超出指定尾部分位数的频率 | 不可只看单次超界 |
| Consecutive exceedance | 连续超界的次数或长度 | 用于区分孤立事件与持续偏离 |

**重要限制：** 价格在 1σ 区间内，不代表市场适合趋势交易；宽幅震荡可能完全发生在常见价格区间内。

### L2 — Regime Alignment（市场状态匹配）

回答：**当前市场的运行结构是否符合 MC 所依赖的市场状态假设？**

建议至少区分以下状态，具体分类定义须另行研究和冻结：

- TREND：具有持续方向性；
- WIDE_RANGE：宽幅、双向波动，方向延续性不足；
- NARROW_RANGE：波动收缩、区间变窄；
- VOL_EXPANSION：波动快速扩张；
- TRANSITION：状态转换中，暂时不能可靠归类；
- UNKNOWN：数据不足或指标冲突。

重点研究市场状态的**转换过程**，而不只是当前标签。

```mermaid
stateDiagram-v2
    [*] --> UNKNOWN
    UNKNOWN --> TREND
    UNKNOWN --> NARROW_RANGE
    TREND --> WIDE_RANGE
    TREND --> VOL_EXPANSION
    WIDE_RANGE --> NARROW_RANGE
    WIDE_RANGE --> TREND
    NARROW_RANGE --> VOL_EXPANSION
    NARROW_RANGE --> TREND
    VOL_EXPANSION --> TREND
    VOL_EXPANSION --> WIDE_RANGE
    TREND --> TRANSITION
    WIDE_RANGE --> TRANSITION
    NARROW_RANGE --> TRANSITION
    VOL_EXPANSION --> TRANSITION
    TRANSITION --> TREND
    TRANSITION --> WIDE_RANGE
    TRANSITION --> NARROW_RANGE
    TRANSITION --> VOL_EXPANSION
```

此图只是待研究的状态关系示意，不代表已批准的状态机，也不代表所有转换都已被数据证实。

**本层的重点研究问题：**

> MC 能否在宽幅震荡形成初期，识别趋势交易环境正在恶化？

不能只凭一次反向 K 线或一次波动率上升作出判断。需要研究方向延续性、双向穿越、回撤结构、波动扩张和持续时间等证据。

### L3 — Multi-Timeframe Alignment（多周期匹配）

回答：**小周期交易环境是否得到大周期环境支持，或至少没有与大周期明显冲突？**

建议研究 W1、D1、H4 与实际执行周期之间的关系：

- W1：较大范围的市场背景和主要风险区域；
- D1：中期结构、趋势阶段与状态转换；
- H4：较接近执行层的结构变化；
- 更低周期：用于观察实际入场附近的短期行为，不应取代大周期判断。

```mermaid
flowchart TD
    W[W1 MC Context] --> D[D1 MC Regime]
    D --> H[H4 MC Structure]
    H --> X[Execution-Time Observations]
    W --> R[Cross-Timeframe Consistency]
    D --> R
    H --> R
    X --> R
    R --> O[MTF Alignment Diagnostic]
```

多周期不一致不应被简单处理成“少数服从多数”。应保留每个周期的独立结果，并明确冲突发生在哪个周期、方向和维度。

### L4 — Predictive Validity（预测有效性）

回答：**MC 在预测时点给出的概率分布，是否持续得到之后真实行情的支持？**

每次预测都应保存不可变的预测快照：

- prediction timestamp；
- instrument / pair；
- timeframe / horizon；
- model and configuration version；
- simulation sample size；
- predicted distribution / quantiles；
- volatility and regime assumptions；
- data range and data quality；
- subsequent realized outcome；
- scoring result。

建议研究：

| 验证项 | 研究目的 |
|---|---|
| Interval coverage | 预测区间的实际覆盖率是否接近其名义覆盖率 |
| Quantile loss | 预测分位数是否准确 |
| Distribution score | 整体预测分布是否具有校准度 |
| Rolling calibration | 校准表现是否随时间恶化 |
| Regime-conditional performance | 不同市场状态下的预测表现是否不同 |
| Tail calibration | 极端行情的风险是否被系统性低估 |

不能只比较预测方向是否正确。MC Alignment 的核心对象是**分布预测质量**，不是单一方向命中率。

## 4. Alignment 状态定义（候选）

建议使用以下诊断状态。具体阈值和组合规则暂不定义，必须经过历史回放与样本外验证。

| 状态 | 含义 | 解释 |
|---|---|---|
| ALIGNED | 关键统计特征与模型假设基本一致 | 当前未发现显著模型适配问题 |
| DEGRADED | 一个或多个维度出现持续或明显偏离 | 模型解释力可能下降 |
| MISALIGNED | 市场结构或分布与模型假设明显不符 | 当前模型不宜被当作可靠环境描述 |
| UNVERIFIED | 数据不足、质量不合格或验证尚未完成 | 不能声称模型匹配或不匹配 |

### 状态判定纪律

- 不得仅凭单个 1σ / 2σ 价格阈值决定最终状态。
- 不得把 ALIGNED 翻译成“可以正常交易”。
- 不得把 MISALIGNED 自动翻译成“必须平仓”。
- UNVERIFIED 必须是正式状态，不能为了得到结论而强行分类。
- 必须输出触发该状态的具体证据、数据窗口和模型版本。

## 5. Path Density：真实路径相对于模拟路径的位置

MC Path Density 值得单独研究，但必须严格定义。

建议区分：

1. **Point-wise density：** 某个时点的真实价格相对于模拟价格分布的位置；
2. **Path-wise likelihood / distance：** 一段真实路径相对于模拟路径集合的整体相似程度；
3. **Path feature comparison：** 比较最大回撤、方向持续性、波动聚集、反转次数和区间宽度等路径特征。

```mermaid
flowchart LR
    A[MC simulated paths] --> C[Path distribution / features]
    B[Observed live path] --> D[Observed path features]
    C --> E[Distance / percentile / density analysis]
    D --> E
    E --> F[Typical region]
    E --> G[Low-density region]
    E --> H[Outside calibrated support]
```

**关键限制：**

- 单一时点落在高密度区域，不代表整段路径典型。
- 真实路径落在低密度区域，不代表一定出现交易机会。
- 不能把“最密集路径”当作未来必然路径。
- Path Density 的计算必须处理路径之间的时间对应关系，不能任意比较不同 horizon 的路径。
- 需要防止模拟路径与真实路径使用重叠未来数据造成前视偏差。

## 6. 与交易策略、仓位和退出机制的边界

MC Alignment 是环境诊断层，不是执行层。

```mermaid
flowchart TD
    A[MC Alignment] --> B[Market Environment Evidence]
    B --> C[Strategy Evaluation]
    C --> D[Entry Decision]
    D --> E[Risk Authorization]
    E --> F[Execution]
    G[Exit Risk Management] --> F
    A -. diagnostic evidence only .-> G
```

职责边界：

| 模块 | 负责什么 | 不负责什么 |
|---|---|---|
| MC Alignment | 判断模型与当前市场的统计适配程度 | 不直接产生开仓/平仓指令 |
| Strategy | 判断当前环境是否适合策略寻找机会 | 不篡改 MC 诊断结果 |
| Position / Risk Management | 管理风险预算和仓位暴露 | 不因单次统计超界而自动扩大风险 |
| Exit Risk | 管理已开仓头寸面临的风险 | 不把 MC 状态当作唯一退出依据 |
| Execution | 执行已授权动作 | 不自行推断策略意图 |

**明确不采纳的未经验证规则：**

- “在 1σ 内就正常交易”；
- “在 1σ–2σ 就缩小仓位并扩大止损”；
- “超过 2σ 就一律停止交易”；
- “波动率超过 MC 95th percentile 就自动停止交易”；
- “CHF 货币对一律使用更宽止损”。

这些规则可能成为研究假设，但在获得证据前不得成为生产行为。

## 7. CHF 货币对：作为压力测试样本，而非特殊规则

NZDCHF、EURCHF、CHFJPY 可作为研究样本，用来检验 MC Alignment 在不同结构下的表现。

研究时应避免先验断言 CHF 一定具有某种固定分布。应通过数据验证：

- 不同 CHF 货币对的波动分布是否不同；
- CHF 强势阶段是否伴随相关性结构变化；
- 风险事件和流动性变化是否导致尾部偏离；
- 相关性是否随市场状态改变；
- 模型对上行和下行风险是否存在系统性偏差。

不得仅凭“CHF 是避险货币”就推定某一相关性或波动特征始终成立。

## 8. 建议的研究顺序

### Phase A — 定义和数据审计

1. 列出当前 MC 的输入、输出、预测 horizon 和模拟假设。
2. 确认历史预测结果是否有时间戳快照，能否避免事后重算。
3. 确认真实价格、收益、波动率数据的时间对齐方式。
4. 检查缺失数据、异常数据、市场休市和报价质量。
5. 明确每项指标的计算定义，不先设交易阈值。

**验收标准：** 能够从任意一条历史预测记录，恢复当时模型实际知道什么、输出什么，以及随后真实发生什么。

### Phase B — L1 Distribution Alignment

1. 计算历史样本外预测区间覆盖率。
2. 比较实际波动率与 MC 波动率分布。
3. 分析尾部超界频率及连续超界现象。
4. 按货币对、周期、horizon 和市场状态分组。
5. 检查上行和下行偏差是否对称。

**验收标准：** 所有统计量都有明确公式、样本定义、时间窗口和可复现结果。

### Phase C — L2 Regime Alignment

1. 定义趋势、宽幅震荡、窄幅震荡和波动扩张的可测量特征。
2. 研究状态转换，而不只做静态分类。
3. 回放历史上已知的宽幅震荡阶段。
4. 检查是否能在双向损失发生前提供有用的环境变化证据。
5. 报告误报、漏报和识别延迟。

**验收标准：** 对“宽幅震荡形成初期”的识别能力有历史证据，不以个别成功案例代替统计验证。

### Phase D — L3 Multi-Timeframe Alignment

1. 固定各周期的时间边界和数据截止时间。
2. 记录 W1、D1、H4 的独立 MC 结果。
3. 定义周期冲突的表达方式。
4. 研究大周期信息是否改善对小周期交易环境的解释。
5. 检查是否存在重复使用同一信息造成的虚假一致性。

**验收标准：** 多周期结果可追溯、可解释，且没有把周期投票机制未经验证地写成交易规则。

### Phase E — L4 Predictive Validity

1. 建立滚动样本外验证。
2. 评估区间覆盖率、分位数损失和分布校准。
3. 按 Regime 分层评估。
4. 比较不同历史窗口和模型版本。
5. 记录模型失准发生的时间、持续长度和恢复情况。

**验收标准：** 能回答模型何时开始失准、在哪些状态失准、失准程度如何，以及证据是否足以支持重新校准。

## 9. 最低日志字段建议

以下是研究字段建议，不代表现有系统已经具备这些字段。

| 字段 | 说明 |
|---|---|
| `event_time` | 观测或预测时间 |
| `instrument` | 货币对 |
| `timeframe` | 周期 |
| `forecast_horizon` | 预测跨度 |
| `mc_model_version` | MC 模型版本 |
| `mc_config_hash` | 参数配置标识 |
| `data_snapshot_id` | 输入数据快照标识 |
| `predicted_quantiles` | 预测分位数 |
| `predicted_volatility_distribution` | 模拟波动率分布摘要 |
| `realized_return` | 后续实际收益 |
| `realized_volatility` | 后续实际波动率 |
| `regime_observation` | 实际观察到的市场状态 |
| `alignment_component_scores` | 各层独立诊断结果 |
| `alignment_state` | 最终诊断状态 |
| `evidence_refs` | 支持结论的数据或日志引用 |

日志必须区分：**预测时已知信息**与**结果发生后才知道的信息**。

## 10. 当前不作出的决定

本文件不批准以下事项：

- 修改现有 MC 计算方式；
- 修改 MC Regime 的交易权限；
- 新增自动开仓、平仓或暂停交易行为；
- 修改 SL、TP、仓位或风险预算；
- 引入未经验证的 1σ、2σ、20% 或 95th percentile 固定规则；
- 将某一货币对（包括 CHF 货币对）设定为永久特殊规则；
- 以 Dashboard 展示替代统计验证。

## 11. 本阶段最重要的研究问题

优先研究：

> **MC 能否在宽幅震荡形成初期，识别市场正从趋势环境转入双向、高波动、低方向延续性的状态？**

必须回答：

1. 宽幅震荡如何被客观定义？
2. 它与普通趋势回撤如何区分？
3. 哪些特征在状态转换早期已经出现？
4. MC 是否能在实际双向止损之前识别这些特征？
5. 识别提前量是多少？
6. 误报会让多少本来可交易的大行情被错过？
7. 在 W1、D1、H4 上观察，是否能提高识别质量？
8. 相比现有 MC Regime，新增信息是否真正改善判断？

最终目标不是识别所有行情，也不是追求零亏损，而是验证系统能否更可靠地识别**自己不擅长的市场环境**，从而把风险和交易机会分开管理。

---

**文档状态：DRAFT — Research Only**  
任何进入生产系统的行为变化，均须另行提交严格任务书、证据、验收标准和明确授权。
