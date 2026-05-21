# Column 分类分级报告

## 汇总

- Total columns: 6
- Classified columns: 5
- Review required columns: 1

## 等级统计

| Security Level | Count |
|---|---:|
| 3级 | 2 |
| 4级 | 3 |

## 需要人工复核

| Table | Column | Reason | Candidate Paths |
|---|---|---|---|
| medical_settlement | created_at | LLM result is missing classification_path. |  |

## Column 分类分级明细

| Table | Column | Type | Description | Classification Path | Security Level | Level Name | Sharing Policy | Open Policy | Basis | Confidence | Review Required |
|---|---|---|---|---|---|---|---|---|---|---:|---|
| patient | patient_name | varchar | 患者姓名用于医疗服务中的身份确认 | 基础资源 / 服务范围与对象 / 患者 / 患者信息 | 3级 | 一般数据3级 | 有条件共享 | 有条件开放 | 字段名为 patient_name，类型为 varchar，描述明确指向‘患者姓名用于医疗服务中的身份确认’，与‘患者信息’分类下‘身份识别’语义完全一致；该路径是所有候选中层级最合理、语义最直接、无业务场景过度限定的通用归类。 | 0.95 | False |
| patient | id_card_no | varchar | 患者身份证件号码 | 主题资源 / 电子病历数据库 / 基础字典 / 患者主索引 | 4级 | 一般数据4级 | 有条件共享 | 不予开放 | 字段语义为患者唯一身份标识（身份证件号码），与‘患者主索引’定义中‘记录患者基本身份信息和唯一标识’完全匹配，且该路径明确包含‘身份证号’作为核心内容，语义覆盖最精准。 | 0.95 | False |
| patient | diagnosis_result | text | 患者诊断结果 | 基础资源 / 服务范围与对象 / 患者 / 患者敏感信息 | 4级 | 一般数据4级 | 有条件共享 | 不予开放 | 字段名为diagnosis_result，描述为'患者诊断结果'，直接对应分类说明中'患者的病历、诊断结果、治疗方案等高度私密数据'，且match_profile中positive_terms明确包含'诊断结果''患者诊断结果''高度私密数据''需严格保密以防止泄露'，语义覆盖完整、无业务场景强约束，是最具泛化性和权威性的匹配。 | 0.98 | False |
| patient | treatment_plan | text | 患者治疗方案 | 基础资源 / 服务范围与对象 / 患者 / 患者敏感信息 | 4级 | 一般数据4级 | 有条件共享 | 不予开放 | 字段语义为'患者治疗方案'，属于高度私密的临床诊疗内容，直接匹配'患者敏感信息'分类定义中明确列举的'治疗方案'，且该路径强调保密性与伦理合规，语义覆盖最完整、层级最权威。 | 0.95 | False |
| medical_settlement | insurance_amount | decimal | 医保结算金额 | 业务资源 / 医疗服务(医院) / 医疗管理 / 医保接口管理 | 3级 | 一般数据3级 | 有条件共享 | 有条件开放 | 字段名为insurance_amount，描述为'医保结算金额'，语义明确指向医院侧医保结算环节的核心业务数据，与'医保接口管理'路径中'处理医保报销、结算'的职责高度一致；该路径比'互联网+医疗保障结算服务'更贴合传统医院信息系统（medical_settlement表）的上下文，且rank和score更高。 | 0.92 | False |
| medical_settlement | created_at | datetime | 记录创建时间 |  |  |  |  |  | 未形成可信分类结论，需要人工复核。 | 0 | True |
