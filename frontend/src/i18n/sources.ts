import { labelsFor, currentLanguage, t } from '../i18n';

// The backend ships edition-specific method notes alongside canonical data. Only
// recognize its own templates here. Provider names, geography and series IDs,
// statistics, formula inputs and unsolicited text must never be rewritten.
const methodFragments: Record<string, string> = {
  'Public anchor': '公共参考点', 'Reference junction node': '参考交叉口',
  '35 m corridor around all same-name borough roadbeds; may be disconnected': '行政区内所有同名道路两侧 35 米范围，各路段可能不相连',
  'DCP 25D NTA or broader NTA proxy footprint': 'DCP 25D NTA 或范围更广的近似 NTA 区域',
  '250 m outer strip around the named NYC Parks or DCP NTA footprint': '指定 NYC Parks 或 DCP NTA 区域向外延伸 250 米的地带',
  'Unsupported geography': '不支持该地理范围',
  'no confirmed residential NTA at point; nearby NTAs only': '未核实参考点所属的住宅 NTA，仅使用邻近的 NTA',
  'residential NTA at point': '参考点所在的住宅 NTA',
  '. Containing first if any, then ≥1% of a 400 m (NTA) or 600 m (ZCTA) circle before provider filtering': '。优先选取包含参考点的区域，再选取占半径 400 米（NTA）或 600 米（ZCTA）圆形范围至少 1% 的区域，最后按数据商筛选',
  'at least 1% area overlap, largest first': '重叠面积至少 1%，按面积从大到小排列',
  '. DCP NTA / OTI ZCTA proxies, not postal or rental boundaries or walking distances.': '。使用 DCP NTA 或 OTI ZCTA 作为参考，不代表邮政或租赁市场边界，也不代表步行距离。',
};
const suffixes: Record<string, string> = {
  ': insufficient usable stations; no estimate.': '：可用气象站不足，无法估计。',
  ': only one eligible site; no cross-station comparison.': '：仅一个气象站符合条件，无法进行多站比较。',
  ': area overlap context, not a postal or provider boundary.': '：仅供了解区域重叠情况，不代表邮政或数据商划定的边界。',
  ': no verified local correspondence; try broader borough context.': '：没有核实的当地对应区域，请尝试查看行政区背景。',
  ': no accepted HUD schedule. No carry-forward.': '：暂无通过核验的 HUD 标准，不沿用往期数据。',
  ': NYC relevance based on ZCTA overlap only; postal coverage in NYC not established.': '：仅按 ZCTA 重叠判断与纽约市的关联，尚未确认邮政覆盖范围。',
};
const origins: Record<string, string> = {
  landmark: '公共地标', district_centroid: '社区辖区质心', borough_centroid: '行政区质心', city_reference: '全市参考点',
};
const measures: Record<string, string> = {
  population: '居民人口', housing_units: '住房套数', occupied: '已入住住房套数', rate: '折算请求数', rate_per_day: '入选日的日均折算请求数',
  pre_1960_pct: '1960 年前建成的住房占比', per_1000_units: '每千套住房 HPD 违规数', per_1000_people: '每千人 HPD 违规数',
  requests_per_1000_units: '每千套住房 311 请求数', requests_per_1000_people: '每千人 311 请求数',
  violations: 'HPD 违规数', requests: '311 请求数', asking: '挂牌租金', inventory: '在租挂牌量', zori: 'ZORI',
};
function measure(key: string) {
  return Object.hasOwn(measures, key) ? measures[key] : t(key);
}
export function sourceNote(note: string, language = currentLanguage()) {
  const { t } = labelsFor(language);
  if (language === 'en') return note;
  const translated = t(note);
  if (translated !== note) return translated;
  const weather = note.match(/^Minimum (\w+) coverage ([\d.]+)%. Distance in km from (\w+) \(city reference: mean of borough centroids\)\.$/);
  if (weather) return `最低 ${weather[1]} 覆盖率 ${weather[2]}%。距离以公里为单位，从${origins[weather[3]] ?? weather[3]}起算（全市参考点为五个行政区质心的均值）。`;
  const preliminary = note.match(/^Preliminary nClimGrid month\(s\): (.+); others scaled. Missing days excluded\.$/);
  if (preliminary) return `nClimGrid 初步数据月份：${preliminary[1]}；其他月份已校准。不计缺测日。`;
  const stations = note.match(/^Requested but not used \(coverage, distance or method\): (.+)$/);
  if (stations) return `因覆盖、距离或方法限制而未采用的指定气象站：${stations[1]}`;
  const exposure = note.match(/^(.+) · (TAVG|TMIN|TMAX|SNOW|PRCP|SNWD) (grid|idw|mean|station|proxy): (.+)$/);
  if (exposure) return `${t(exposure[1])} · ${exposure[2]} ${t(exposure[3])}：${t(exposure[4])}`;
  const survey = note.replace('2020–2024 five-year', '2020–2024 五年期').replace('2025 one-year', '2025 一年期');
  const base = survey.match(/^ACS (.+) survey estimates, not counts\. Published 90% MOEs;/);
  if (base) return `ACS ${base[1]}调查估计值，并非精确计数。采用已发布的 90% 置信误差限；合并误差限为近似值（平方和开方、子集公式或比值公式）。空值表示无可用数据。`;
  const rates = survey.match(/^(.+) · rate = selected 311 requests × (\d+) \/ ACS (.+) (\w+)\. Fixed survey baseline/);
  if (rates) return `${rates[1]} · 折算请求数 = 所选 311 请求数 × ${rates[2]} ÷ ACS ${rates[3]}${measure(rates[4])}。各年采用同一基数，不代表年化率、人数、事件数或故障住房占比。行政区结果排除未注明行政区的请求，全市结果包含这些请求。列出基数误差限，未推算请求率区间。`;
  const hpd = survey.match(/^All selected violations per 1,000 ACS (.+) housing units \(B25001\) or residents \(B01003\)\./);
  if (hpd) return `所选违规数按 ACS ${hpd[1]}每千套住房（B25001）或每千名居民（B01003）折算。分母固定，不代表 2026 年估计值、年化率或风险占比。`;
  const association = note.match(/^(?:Descriptive )?(\w+) vs (\w+)(?:; one pair per borough\.|: one pair per borough, descriptive only\.)/);
  if (association) return `${measure(association[1])} 与 ${measure(association[2])}：每个行政区一个配对样本，仅作描述。${note.includes('B25034') ? '1960 年前建成的住房占比来自 ACS B25034。' : ''}${note.includes('significance test') ? '未作调整或显著性检验。' : ''}不作个体或因果推断。`;
  for (const [suffix, text] of Object.entries(suffixes)) {
    if (note.endsWith(suffix)) return `${t(note.slice(0, -suffix.length))}${text}`;
  }
  if (note.endsWith('not postal or rental boundaries or walking distances.')) {
    return Object.entries(methodFragments).reduce((text, [source, label]) => text.replace(source, label), note);
  }
  const months = note.match(/^Only observed months 2025-01 through ([\d-]+) searched; requested interval clipped\.$/);
  if (months) return `已将查询范围缩至有观测的月份：2025-01 至 ${months[1]}。`;
  const missing = note.match(/^(.+): no matching (\w+) series for this geography\.$/);
  if (missing) return `${missing[1]}：该地区没有对应的${measure(missing[2])}序列。`;
  const ranking = note.match(/^(low|high) (\d+) including ties; excluded missing\. Inventory can be very small\.$/);
  if (ranking) return `${ranking[1] === 'low' ? '最低' : '最高'} ${ranking[2]} 项，包括并列值，不计缺失。挂牌量可能很少。`;
  return note.replace(' · DCP NTA → same-name market comparisons only: ', ' · DCP NTA → 仅比较同名市场：');
}

export default {
  // 311 analytical evidence
  borough: '行政区', district: '社区辖区', category: '问题类别', agency: '机构', day: '日', week: '周', month: '月', quarter: '季度', weekday: '星期', total: '合计',
  Monday: '周一', Tuesday: '周二', Wednesday: '周三', Thursday: '周四', Friday: '周五', Saturday: '周六', Sunday: '周日',
  Baseline: '基期', Compared: '对比期', Difference: '差额', Change: '变化', 'Of net change': '占净变化的比例',
  'Prior rank': '基期排名', Rank: '排名', 'Ranks gained': '排名提升', 'Prior share': '基期占比', Share: '占比',
  'Shift (pp)': '变化（百分点）', 'Prior base': '基期分母', 'Share base': '占比分母', 'Net change': '净变化', Days: '天数',
  'Requests / day': '日均请求数', Multiple: '倍数', 'Closed %': '结案率', 'P25 hours': '第 25 百分位（小时）', 'P75 hours': '第 75 百分位（小时）',
  Eligible: '符合条件', 'Other status': '其他状态', 'Missing close': '缺少结案时间', 'Negative time': '负时长', 'Over a year': '超过一年',
  pp: '个百分点', 'Reported area': '上报辖区', code: '编码', 'Base: all categories after exclusions': '分母：排除后剩余的全部类别',
  Excluding: '排除', 'Regular boards only': '仅含常规社区辖区', 'Top {n} in either period': '任一时段排名前 {n} 的类别',
  'No observations returned': '未返回观测值', Cell: '单元格', '{metric} by {groups}': '按{groups}统计{metric}',
  'Each bar is the full base. Gray = share not displayed, not zero.': '每条代表完整分母。灰色表示未展示的份额，不代表零。',
  'Monday labels · first and last weeks include only days in the selected period.': '按周一标记。首尾两周仅包含所选日期范围内的天数。',
  'Top groups only · full bases before ranking.': '仅列排名靠前的分组，分母按排名前的全部记录计算。', 'Tie at cutoff.': '截取处有并列项。',
  'Share of local 311 requests': '各类问题占当地 311 请求的比例', 'Top categories only': '仅列热门类别', Category: '类别',
  'All {n} selected categories': '所选 {n} 类合计', '— means not listed, not zero.': '— 表示未列出，不代表没有请求。', 'More 311 charts': '更多 311 图表',
  // Survey universes, published units and method notes
  'Residents': '居民人数', 'Occupied units': '已入住住房', 'Vacant units': '空置住房', 'Renter-occupied units': '租户居住的住房', 'Owner-occupied units': '自住住房',
  'Median household income in the past 12 months (2024 dollars)': '过去 12 个月家庭收入中位数（2024 年美元）',
  'Median household income in the past 12 months (2025 dollars)': '过去 12 个月家庭收入中位数（2025 年美元）',
  'Median gross rent incl. applicable utilities and fuels (2024 dollars)': '总租金中位数，含适用的水电及燃料费用（2024 年美元）',
  'Median gross rent incl. applicable utilities and fuels (2025 dollars)': '总租金中位数，含适用的水电及燃料费用（2025 年美元）',
  'Vacant': '空置', 'Renter-occupied': '租住', 'Owner-occupied': '自住', 'Built before 1960': '1960 年前建成',
  'In structures of 2+ units': '多户住宅', 'Gross rent ≥30% of household income': '总租金占家庭收入至少 30%',
  'Gross rent ≥50% of household income': '总租金占家庭收入至少 50%', Male: '男性', Female: '女性', 'Under 18': '未满 18 岁',
  'Age 18–64': '18–64 岁', 'Age 65+': '65 岁及以上', 'Built through 1939': '1939 年及以前',
  'Built 1940–59': '1940–59 年', 'Built 1960–79': '1960–79 年', 'Built 1980–99': '1980–99 年', 'Built 2000–19': '2000–19 年', 'Built since 2020': '2020 年及以后',
  '1 unit': '单户', '2–4 units': '2–4 户', '5–19 units': '5–19 户', '20–49 units': '20–49 户', '50+ units': '50 户及以上',
  'Mobile home, boat, RV, etc.': '移动房屋、船屋、房车等', 'Utility gas': '管道燃气', 'Bottled or tank gas': '瓶装或罐装燃气',
  Electricity: '电力', 'Fuel oil, kerosene, etc.': '燃油、煤油等', 'Coal, wood, solar or other fuel': '煤、木材、太阳能等', 'No fuel': '无燃料',
  'Year built · housing units': '住房 · 建成年代', 'Tenure · occupied units': '已入住住房 · 租住与自住',
  'Units by size of structure': '住房 · 每栋户数', 'Heating fuel · occupied units': '已入住住房 · 供暖燃料',
  'Residents · sex': '人口 · 性别', 'Residents · age': '人口 · 年龄', 'Raw rank': '原始排名', Normalized: '折算请求数', 'Rate rank': '折算排名',
  'Selected days': '入选天数', 'Valid weather days': '气象有效天数', 'Selected mean': '入选日均值', 'Normalized / selected day': '折算请求数 / 入选日',
  'All 311 requests': '全部 311 请求', 'NOAA county gridded estimate': 'NOAA 县级网格估计', 'Requests per {scale} {base}': '每 {scale} {base}的请求数',
  'ACS 2025 one-year estimates': 'ACS 2025 一年期估计值', 'ACS 2020–2024 five-year estimates': 'ACS 2020–2024 五年期估计值',
  '* No numeric margin of error reported, not zero uncertainty. Controlled population estimates are not exact headcounts.': '* 未报告数值误差幅度，不等于零误差。人口控制估计不是精确普查人数。',
  'Estimates & methods': '估计值与计算方法',
  'Period requests × scale / estimated base. Not annualized, unique people or share of defective units. No rate interval computed.': '期间请求数 × 倍数 ÷ 估计基数，非年化值，也不代表人数或故障户占比。未推算请求率置信区间。',
  'CDTAs group whole tracts for context only, not Community Districts, reported 311 areas or radii. County medians are not local medians.': 'CDTA 由完整的普查小区组合而成，仅作近似背景，并非社区辖区、311 上报辖区或地标半径。县级中位数不代表当地。',
  'US Census Bureau survey estimates, not exact counts. ± denotes the margin of error at 90% confidence. Derived margins are approximate. pp = percentage points; — = unavailable.': '美国人口普查局调查估计，非精确计数。± 后为 90% 置信水平下的误差限；合并及占比误差为近似值。— 表示无可用值。',
  'Gross rent in {year} dollars covers cash-paying renters and includes applicable utilities and fuel. Not a current listing price.': '总租金按 {year} 年美元计，针对支付现金租金的租户，包括适用的水电及燃料费用，不是当前挂牌价。',
  'Household income in the preceding 12 months, in {year} dollars.': '家庭收入按 {year} 年美元计，涵盖受访前 12 个月。',
  Measure: '指标', 'Raw vs normalized': '折算前后对比', Area: '地区', 'Rank change': '排名变化',
  'One point per borough. Descriptive only, no significance or causal inference.': '每个行政区一个点，仅作描述，不说明显著性或因果。',
  'Map unavailable. See table.': '底图加载失败，请查看数据表。', 'Loading…': '加载中…', 'NYC borough choropleth': '纽约市行政区分布图',
  'Darker = higher; ivory = zero; gray = no data.': '深色值高，米白色为零，灰色为无数据。', 'Before 1960': '1960 年前',
  'Each row totals 100%. Select a legend item for exact shares and bases across areas.': '每行合计 100%。选择图例可对比各地的精确占比与基数。',
  'Requests adjusted for size': '折算请求量对比', 'Median monthly gross rent': '月总租金中位数', View: '查看', 'Borough map': '行政区地图',
  'Historical gross rent, not current listings': '历史总租金，非当前挂牌价', 'Approximate census areas': '近似统计区域', 'More population & housing charts': '更多人口与住房图表',
  'Total population': '总人口', 'Occupied housing units': '已入住住房', 'Renter-occupied housing units paying cash rent': '支付现金租金的租户住房',
  'Renter-occupied housing units, ratio computed': '可计算租金收入比的租户住房', 'Households': '家庭户',
  units: '套', 'USD/year': '美元/年', 'County / borough': '县 / 行政区', 'New York city (place)': '纽约市（城市）',
  'Distinct boroughs': '不同行政区', 'CDTA (approximate context only)': '社区统计区（CDTA，仅作近似参考）',
  'No corresponding CDTA estimate. Do not infer local values.': '无对应的社区统计区估计值，不应据此推断当地情况。',
  'CDTA sums of whole tracts, not Community District boundaries, reported 311 districts or a radius. No district normalization.': '社区统计区按完整普查小区加总，并非社区辖区、311 上报辖区或指定半径。未作辖区规模折算。',
  'County context only; no local median is computed from tract medians.': '仅提供县级背景，不用普查小区中位数推算当地中位数。',
  'Published city/county population is controlled (*****): no numeric MOE, not an exact headcount.': '已发布的市、县人口为控制估计值（*****），不提供数值误差限，并非精确人数。',
  'Historical median gross rent, not asking rent, availability or a forecast.': '历史总租金中位数，不代表挂牌租金、房源供应或未来预测。',
  'Exposure uses valid nominal days only (at_least inclusive, below exclusive). weather_mean and count are over selected days. Compare rate_per_day when exposure lengths differ.': '仅使用有记录的气象日（含下限，不含上限）。气象均值和请求数仅统计入选日。各地入选天数不同时，应比较日均折算请求数。',
  // Housing and rental context. Leave legally required provider credits verbatim.
  'Order codes (combined without duplicates): {codes}. Official categories: {categories}': '指令代码（合并去重）：{codes}。官方类别：{categories}',
  'share_pct uses all selected violations in that area before top. Distinct buildings overlap across groups. No matching notices ≠ no hazards.': '占比分母包含该地区排名筛选前的所有选定违规。楼栋可能在不同分组中重复出现。没有匹配的通知并不意味着没有隐患。',
  'HPD violations': 'HPD 违规通知', 'Distinct buildings cited': '涉及楼栋数（去重）', 'Active HPD buildings': 'HPD 在册活跃楼栋',
  'Violations in active inventory': '匹配在册活跃楼栋的违规数', 'Cited active buildings': '涉及的在册活跃楼栋数',
  'Violations per 100 active buildings': '每百栋在册活跃楼栋违规数', 'Share of active buildings cited': '在册活跃楼栋涉及违规的比例',
  'ACS housing units': 'ACS 住房套数', 'HPD per 1,000 housing units': '每千套住房 HPD 违规数', 'Share of selected violations': '所选违规中的占比',
  '311 requests': '311 请求数', '311 per 1,000 housing units': '每千套住房 311 请求数', 'ACS residents': 'ACS 人口',
  'HPD per 1,000 residents': '每千人 HPD 违规数', '311 per 1,000 residents': '每千人 311 请求数',
  'HPD rank by count': '违规数量排名', 'HPD rank per 1,000 units': '每千套违规数排名', 'Housing built before 1960': '1960 年前建成的住房占比',
  'Information order': '告知性命令或通知', Heat: '供暖', 'Hot water': '热水', 'Heat & hot water': '供暖及热水',
  Mold: '霉菌', Leaks: '漏水', Plumbing: '管道及洁具', Pests: '虫鼠害',
  'HPD district': 'HPD 社区辖区', Class: '等级', 'Issue month': '签发月份', 'Status at collection': '采集时状态',
  'Detailed status at collection': '采集时详细状态', 'Notice type': '通知类型', 'Official category': '官方类别', 'Order number': '指令代码',
  'Across boroughs': '行政区关联', Original: '首次发出', Reissued: '重新发出', 'At collection': '采集时', 'Notice sent': '通知发出',
  'Order group': '按代码分组', '311 agencies': '311 受理机构', 'Top {n}': '前 {n} 项', 'Housing violations & methods': '住房违规与计算方法',
  'Counts distinct violations by notice date, including reissues unless filtered. Status as collected, not a historical open inventory or proof of present conditions.': '按违规 ID 去重，以通知发出日为准，默认含重新发出的通知。状态只反映采集时的记录，不是期末未结存量，也不能确认现在的房况。',
  'BuildingIDs are distinct within each row; do not add across rows. Building rates and affected shares use only matches to the active HPD Building inventory as collected, not all NYC buildings or a period-end census.': '楼栋按 HPD 的 BuildingID 在每行去重，不可跨行相加。在册基数只含采集版本中活跃且阶段为 Building 的记录，不是全市所有建筑或期末楼栋数。每百栋违规数和涉及楼栋比例只用与该基数匹配的分子。',
  'Per 1,000 = period count × 1,000 / matching ACS estimated total housing units or residents. Not annualized or a share of households.': '每千套或每千人折算值 = 本期条数 × 1,000 ÷ 同地区 ACS 全部住房套数或居民人口估计，不是年化率或受影响住户比例。',
  'Districts from HPD building records are not reported 311 areas, ACS areas or landmark radii.': '按 HPD 楼栋档案的社区辖区统计，不等于 311 上报辖区、ACS 统计区或地标半径。',
  '— means unavailable.': '— 表示无可用值。', Scope: '范围', Observed: '观测期', 'HPD measure': 'HPD 指标',
  'Housing data: ACS estimates; see evidence for survey period.': '住房数据为 ACS 调查估计，年份见数据说明。',
  'Area and period comparisons, not matched cases.': '按同期地区汇总对比，不是逐条配对。',
  'Based on ACS estimated total housing units.': '按 ACS 全部住房估计折算。', 'Based on ACS resident population estimates.': '按 ACS 居民人口估计折算。',
  'Matches to the active HPD inventory as collected, not historical stock.': '仅匹配采集版 HPD 在册活跃楼栋，非历史存量。',
  'Housing analysis': '住房分析', 'More housing violation charts': '更多住房违规图表',
  '311 requests by creation vs HPD violations by issuance: same period, separate area aggregates. No complaint linkage. Reporting and inspection selection differ.': '311 请求按创建日期、HPD 违规按签发日期在同一时段分别按地区汇总。未逐条关联，投诉和检查的选择机制不同。',
  'ACS unavailable: no unit or population rates.': 'ACS 不可用，无法按住房套数或人口折算。',
  'HPD inventory board, not CDTA, complaint board, radius or point-in-polygon. No district ACS rates; unaligned rows excluded.': '采用 HPD 名录辖区，不是社区统计区、投诉辖区、地标半径或点位落区。未计算辖区 ACS 比率，排除无法对齐的记录。',
  'StreetEasy rental listings available at any point in the month, not units available now. discount_pct = % with a rent cut.': 'StreetEasy 当月曾挂牌的出租房源，不代表当前可租。discount_pct 为降租房源占比。',
  'HUD Small Area Fair Market Rent: annual ZIP and bedroom gross rent benchmark (USD/month, including tenant-paid utilities), not asking rent, entitlement or a PHA payment standard.': 'HUD 小区域公平市场租金是按邮编和卧室数发布的年度总租金基准（美元/月，含租客承担的水电费），不是挂牌价、应得补贴或当地公共住房机构的支付标准。',
  'Hypothetical equal shares of a supplied monthly rent in USD, excluding unprovided costs. No market observation.': '假设按给定的美元月租均摊，不计未提供的费用，非市场观测。',
  'vs_first: difference from first region per bedroom or, for series, first requested month per region and bedroom. Missing ≠ zero. No carry-forward.': '较首项差额：按卧室数与第一个地区比较；时间序列按地区和卧室数与查询起始月比较。缺失不等于零，不沿用前值。',
  'User scenario': '用户设定的情景', 'User input': '用户输入', 'Initial': '初版', 'Revised': '修订版',
  'Zillow Observed Rent Index (ZORI)': 'Zillow 观察租金指数（ZORI）', 'Median asking rent': '挂牌租金中位数', 'Rental inventory': '月内在租挂牌量',
  'HUD Small Area Fair Market Rent': 'HUD 小区域公平市场租金', 'Hypothetical cost per person': '假设均摊 · 每人月租',
  'Share with a price cut': '月内降价挂牌占比', 'MoM': '环比', 'YoY': '同比', 'Monthly change': '较上月差额',
  'Yearly change': '较上年同期差额', 'vs. first': '较首项差额', 'Supplied whole rent': '给定整套月租', 'Budget': '月预算',
  'Whole unit over budget (+)': '整套超出预算 (+)', 'Equal split': '假设均摊 / 人', 'Per person over budget (+)': '每人超出预算 (+)',
  'Whole unit × 12': '整租 × 12', 'Per person × 12': '每人 × 12', 'Per person': '每人均摊',
  'Smoothed, stock-weighted rent index, not a median or a listing.': '平滑、按住房存量加权的租金指数，不是中位数或房源报价。',
  'Monthly advertised rents, not signed leases or live offers.': '月内挂牌租金，不是签约价或实时房源。',
  'Listings during the month, not homes available today.': '月内曾挂牌的房源，不代表目前可租。',
  'HUD ZIP benchmark, not asking rent, a voucher entitlement or a local payment standard.': 'HUD 邮区基准，不是挂牌价、个人补贴额度或当地支付标准。',
  'Hypothetical equal shares, not available room prices.': '按给定条件均分，不是实际可租的单间价格。',
  'Period': '时段', 'Listings': '套', 'USD / mo': '美元 / 月', 'USD / month': '美元 / 月', '/ 1k homes': '/ 千套', 'Source area ID': '来源地区 ID',
  'Effective dates · revision': '生效区间 · 版本', 'Released': '发布时间', 'Scenario': '假设', 'Acquired': '获取时间', 'Series': '序列',
  'Historical context per 1,000 ACS homes, not conditions that month': '历史背景 · 每千套 ACS 住房，并非当月房况',
  'Rent data & methods': '租金与计算方法', 'Reference areas are not landmark radii. Postal ZIPs are distinct from Census ZCTAs.': '所列市场或邮区仅作地区参照，不代表地标半径。邮政 ZIP 与人口普查 ZCTA 边界并不等同。',
  'Hypothetical split among {people} people, not a quoted room price.': '假设整套租金由 {people} 人均摊，不代表单间报价。',
  'Gap = monthly cost minus budget. Positive means over budget.': '差额为月费用减预算；正数表示超支。', 'Annual costs assume an unchanged monthly amount.': '年支出假设月租不变。',
  'Price cuts measure the share of listings reduced in that month, not the size of the cut. Thin inventory can make the median volatile.': '降价占比是月内下调过挂牌价的房源比例，不是降价幅度。挂牌量少时，中位数容易波动。',
  '— means unavailable, not zero.': '— 表示未提供，不代表零。', 'Gaps indicate missing observations. No carry-forward.': '断线或空白表示缺少观测，未用前月值填补。',
  Chart: '图表', 'Compare in table': '看对比表',
  'Per person: solo studio or 1 BR, hypothetical {people}-way split for 2 BR (not a room quote)': '按每人费用看：开间和一居独住，两居假设 {people} 人均摊（非单间报价）',
  'Some groups have fewer than 10 listings; those medians may be volatile.': '部分月份或地区的挂牌量不足 10 套，中位数可能波动较大。',
  'Rental analysis': '租金分析', 'More rental charts': '更多租赁图表',
  // NOAA and weather / 311 methods
  'Daily high': '最高气温', 'Daily low': '最低气温', 'Mean temperature': '平均气温', 'Snowfall': '降雪量', 'Snow depth': '积雪深度',
  'Station series': '站点序列', 'Station proxy': '站点代理', 'Station mean estimate': '多站均值估计', 'Distance-weighted estimate': '距离加权估计',
  'Gridded county estimate': '县级网格估计', 'public landmark': '公共地标', 'district centroid': '社区辖区质心', 'borough centroid': '行政区质心',
  'mean of borough centroids': '五区质心均值', 'Outside NYC': '纽约市外', 'Weather station locations': '气象站分布',
  'Map unavailable. See station table.': '底图不可用，请查看气象站表。', 'Loading local boundaries…': '正在加载本地底图…', External: '市外参考站',
  'Inspect station': '查看气象站', 'to NYC boundary': '至纽约市界', 'Usable days; TAVG days derived from highs and lows': '可用日数；平均气温中按高低温推算的天数',
  'Station coverage · usable days by variable': '气象站覆盖 · 各变量可用日数', 'Weather station': '气象站', 'Of TAVG, derived': '其中推算 TAVG',
  'Station network': '气象站网络', 'Latitude': '纬度', 'Longitude': '经度', 'Zero days means no usable data, not a reading of zero.': '0 天表示没有可用数据，不代表测量值为零。',
  'Station availability by area': '各地区可用气象站', 'Coverage variable': '覆盖率指标', 'All stations': '全部气象站', 'Any data': '可用站', 'Complete': '完整',
  'Station-days': '站日', 'Complete = all {days} days. Station-days sum usable days across stations. TAVG includes derived values.': '完整站：{days} 天均有值。站日是各站可用日数之和。均温含推算值。',
  Mean: '均值', 'Sample size': '样本数', 'Station count': '气象站数', Slope: '斜率', Intercept: '截距', Median: '中位数', Derived: '推算',
  'Usable periods': '可用期数', 'Omitted periods': '未纳入期数', 'Periods with estimates': '含推算的期数', 'Common periods': '共同期数',
  'Mean range': '平均极差', 'Largest range': '最大极差', 'Within-group sample': '组内样本', 'Within month and weekday r': '月与星期组内 r',
  'Differenced sample': '差分样本', 'Differenced r': '差分 r', 'Mean requests': '请求均值', 'Paired total (mm)': '配对期合计（毫米）',
  'Calendar days': '日历天数', 'Usable days': '有效天数', 'Missing days': '缺测天数', 'Daily mean': '日均值', 'Usable days total (mm)': '有效日总量（毫米）',
  'Partial weeks': '不满周数', 'Days in partial weeks': '不满周天数', 'Distance (km)': '距离（公里）', Lag: '滞后', 'Same-period pairs': '同期可用配对',
  'Compare series': '选择对比序列', 'by {grain}': '按{grain}', 'Weekly plots and pairs use full weeks. Partial edge weeks do not imply missing observations.': '折线和周配对仅用完整周。首尾不满周不等于观测缺失。',
  'Usable / total periods. Gaps are missing values.': '可用期数 / 总期数；断线为缺测。', 'Open markers include derived TAVG.': '空心点含推算均温。',
  'Inspect one series': '查看单个序列', 'Scatter lag': '散点图滞后', 'No matching observations for this lag.': '当前滞后没有可配对观测。', 'Correlation by lag': '相关系数与滞后',
  'Contributors & aligned values': '数据来源与逐期记录', Date: '日期', Contributors: '参与站数', 'Derived station-days': '推算站日',
  'Same-period requests': '同期请求', 'Reporting station IDs': '有数据的气象站 ID', 'Monthly weather': '逐月天气', 'Weather by area': '地区天气对比',
  'Darker blue = more precipitation.': '蓝色越深，降水量越大。', 'Blue to orange = cold to warm.': '蓝色至橙色：由冷至暖。',
  '— indicates an incomplete period.': '— 表示时段不完整。', 'Station coverage': '气象站覆盖', 'Data & methods': '数据与方法',
  '{count} stations': '{count} 站', 'Station distances from': '计算气象站距离的起点', 'County-area grid estimates are not station or landmark observations.': '网格数据为县域平均估计，不是站点或地标实测。',
  'Agencies': '受理机构', 'Full period · usable days': '全时段 · 有效日', Association: '关联分析', 'By interval': '分箱统计', 'Complete weeks': '完整周统计', 'Weather summary': '气象统计',
  days: '天', weeks: '周', 'Weather at t vs requests at t+k. Positive lag ({grain}) means weather first. Never sum station samples. Association is not causation.': '气象 t 对应请求 t+k；正滞后为气象在先（单位：{grain}）。各站样本量不可相加。相关不等于因果。',
  'Comparisons, fits and scatter plots use common weather dates within each area. Timelines show all available values.': '同一区域内的比较、拟合及散点限共同有值的气象日期。折线图保留各序列所有可用观测。',
  'Same station coverage as': '相同站点与时段的覆盖详见', 'Methods & limitations': '方法与限制',
  '— means unavailable or inapplicable, not zero. Station means are not area-weighted. A nearby station is a proxy, not a local measurement everywhere.': '— 表示不可用或不适用，不是零。站点均值不代表面积加权值。附近站点是代理，不能代表当地每个位置。',
  'Observation days may differ from local NYC request dates. Season, weekday and reporting behavior may confound the association.': '气象观测日界可能不同于纽约本地请求日期。季节、星期和报告习惯等可能影响相关性。',
  'Station eligibility threshold': '气象站最低可用日占比', 'Derived TAVG is the midpoint of daily extremes, not an hourly average.': '推算均温为日最高、最低气温的中点，不是逐小时平均值。',
  'Monday labels. Weekly plots and pairs omit partial edge weeks; those are not missing days. Sum requests, PRCP and SNOW; average other variables.': '按周一标记，周图和周相关仅取完整周；首尾不足七天的周不属于缺测日。请求、降水及降雪按周求和，其他变量取平均。',
  'Inventory by parent borough, not physical district membership.': '站点按所属行政区列出，并非按实际所在社区辖区划分。',
  'Inventory includes partial and precipitation-only stations. Days per variable include derived TAVG. External stations are not assigned to boroughs.': '站点清单包括仅有部分数据或仅报告降水的站点。各变量天数含推算的 TAVG。市外站点不划入行政区。',
  'No accepted local weather snapshot. No observations available.': '本地暂无已核验的天气快照，无可用观测。',
  'Recent weather is provisional; the latest local day may be partial.': '近期天气为初步数据，最新的本地日可能不完整。',
  'NOAA nClimGrid-Daily county area estimates from interpolated GHCN-Daily fields, not stations or local readings; TAVG from extremes. Prefer period comparisons, not precise individual days.': 'NOAA nClimGrid-Daily 县域估计基于 GHCN-Daily 插值，并非站点或当地实测；TAVG 根据高低温推算。适合时段比较，不宜精确解读单日。',
  'Weather observations do not cover every requested day. Totals include only days with values; not full-period totals.': '天气观测未覆盖所选时段的每一天。合计仅含有值的日期，并非整个时段的总量。',
  'Prefer complete local panel, else complete nearby proxy within 30 km. For a landmark or district use nearest suitable proxy.': '优先采用完整的本地站组，否则采用 30 公里内数据完整的代理站。地标或社区辖区采用最近的合适代理站。',
  'Supplemental TAVG is a local calendar-day mean of hourly observations (>=90% of slots, all 6-hour blocks), not an extremes midpoint.': '补充 TAVG 是当地自然日的逐时观测均值（时段覆盖率至少 90%，每个六小时时段均有记录），并非高低温中点。',
  'Daily estimates require 80% of panel; equal mean or IDW (inverse squared km, floor 0.1 km, at least 3 within 30 km); not area-weighted.': '每日估计要求站组覆盖率达到 80%；使用等权平均或距离平方反比加权（距离不低于 0.1 公里，30 公里内至少 3 站），不按面积加权。',
  'Nearby station comparison includes other boroughs and external sites within 30 km of the reference, not a county estimate. Check common dates before comparing.': '邻近站比较包括参考点 30 公里内其他行政区和市外站点，不是县级估计。比较前请核对共同日期。',
  'Area sensitivity uses nearby stations within 30 km. A proxy may lie outside the complaint area.': '地区敏感性分析使用 30 公里内的邻近站，代理站可能在投诉地区之外。',
  'Station proxy, not local weather measurement. Automatic nearest within 30 km can be outside area.': '使用代理气象站，并非当地实测。自动选择的 30 公里内最近站可能在区域之外。',
  'Derived TAVG = midpoint of TMAX/TMIN, not necessarily a 24-hour mean.': '推算 TAVG 为 TMAX 与 TMIN 的中点，不一定等于 24 小时均温。',
  'Complete Mon–Sun weeks only for chart/fits. Partial edge bins are NOT source gaps. Sum counts, PRCP and SNOW; average other variables. Use daily_n, daily_mean and daily_sum_mm for the full period, including valid days in partial weeks.': '图表和拟合仅纳入周一至周日的完整周，首尾不满周不代表数据源缺失。请求数、PRCP 和 SNOW 求和，其余取平均。全时段采用 daily_n、daily_mean 和 daily_sum_mm，包括不满周的有效日。',
  'Five named boroughs only; unassigned requests have no matching weather panel.': '仅统计五个行政区；未分区请求无匹配气象站组。',
  'Weather day t vs NYC creation date t+lag (grain units); station cutoffs vary. Separate fits, not independent samples. No causal inference.': '以气象日 t 对比纽约请求创建日 t 加滞后期（按统计粒度计）。各站日界可能不同。分别拟合，不视为独立样本，不作因果推断。',
  'Common weather dates only in comparisons and fits within each area.': '每个区域内仅使用气象数据共同可用的日期进行比较和拟合。',
  'Station samples differ; compare n and gaps, not pooled rows.': '不同气象站的样本不同，请比较样本量和缺失情况，不合并记录。',
  'NOAA nClimGrid-Daily county estimate': 'NOAA nClimGrid-Daily 县级估计', 'External references': '市外参考站', 'simultaneous range': '同期极差',
  grid: '县级网格估计', mean: '均值', station: '站点', proxy: '代理站', idw: '距离加权',
};
