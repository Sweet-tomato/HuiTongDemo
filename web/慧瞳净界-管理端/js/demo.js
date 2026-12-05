/* ---- 10-demo.js ---- */
/* ============================================================
   演示数据与演示接口实现
   —— 所有字段名严格对齐《接口说明-正式版》，仅作为结构示例；
      顶部常驻“演示数据”标识，不与真实服务混淆。
   ============================================================ */

const NOW = Date.now();
const BACK = m => new Date(NOW - m * 60000).toISOString();
const AHEAD = m => new Date(NOW + m * 60000).toISOString();

const DEMO = (() => {
  const stations = [
    { id: 'ST-A', code: 'HT-001', name: '曹杨三村垃圾房', address: '一号楼东侧连廊', lat: 31.244770, lng: 121.396167, camera: 'CAM-01', edge_device: 'EDGE-01', online: true, fill_ratio: 0.86, phase: 'day', cleaner: '陈建国', grid_member: '王琳', property_owner: '李健', eta_minutes: 42, rtsp_url: 'rtsp://192.168.1.20:554/stream1' },
    { id: 'ST-B', code: 'HT-002', name: '曹杨一村桶站', address: '中心广场西侧', lat: 31.241423, lng: 121.401938, camera: 'CAM-02', edge_device: 'EDGE-01', online: true, fill_ratio: 0.42, phase: 'day', cleaner: '陈建国', grid_member: '王琳', property_owner: '李健', eta_minutes: 168, rtsp_url: 'rtsp://192.168.1.21:554/stream1' },
    { id: 'ST-C', code: 'HT-003', name: '曹杨四村分类亭', address: '西门内侧 3 米', lat: 31.237589, lng: 121.398548, camera: 'CAM-03', edge_device: 'EDGE-02', online: true, fill_ratio: 0.63, phase: 'day', cleaner: '周敏', grid_member: '赵磊', property_owner: '李健', eta_minutes: 96, rtsp_url: 'rtsp://192.168.1.22:554/stream1' },
    { id: 'ST-D', code: 'HT-004', name: '枣阳园垃圾房', address: '枣阳园（枣阳路）', lat: 31.239158, lng: 121.399178, camera: 'CAM-04', edge_device: 'EDGE-02', online: true, fill_ratio: 0.28, phase: 'day', cleaner: '周敏', grid_member: '赵磊', property_owner: '李健', eta_minutes: 240, rtsp_url: 'rtsp://192.168.1.23:554/stream1' },
    { id: 'ST-E', code: 'HT-005', name: '杏杨园垃圾房', address: '杏杨园小区内', lat: 31.238902, lng: 121.398028, camera: 'CAM-05', edge_device: 'EDGE-03', online: true, fill_ratio: 0.95, phase: 'day', cleaner: '陈建国', grid_member: '王琳', property_owner: '李健', eta_minutes: 12, rtsp_url: 'rtsp://192.168.1.24:554/stream1' },
    { id: 'ST-F', code: 'HT-006', name: '长风四村垃圾房', address: '长风四村（金沙江路）', lat: 31.231447, lng: 121.393182, camera: 'CAM-06', edge_device: 'EDGE-03', online: false, fill_ratio: 0.55, phase: 'night', cleaner: '周敏', grid_member: '赵磊', property_owner: '李健', eta_minutes: 120, rtsp_url: 'rtsp://192.168.1.25:554/stream1' }
  ];

  const S = id => stations.find(s => s.id === id);

  function tsLine(ts, kind, message, payload) {
    return { ts, kind, message, payload: payload || {} };
  }

  let seq = 2400;
  function mkCase(o) {
    const ev = EVENT[o.event_type];
    const st = S(o.station_id);
    const level = o.level || ev.level;
    const role = o.role || ev.roles[0];
    seq += 1;
    const c = {
      id: o.id || 'C-' + seq,
      station_id: st.id,
      station_name: st.name,
      event_type: o.event_type,
      event_name: ev.name,
      level,
      level_name: level === 'P0' ? '紧急' : level === 'P1' ? '高' : '中',
      status: o.status,
      status_name: STATUS[o.status],
      role,
      role_name: ROLE[role],
      assignee: role === 'cleaner' ? st.cleaner : role === 'grid' ? st.grid_member : st.property_owner,
      hit_frames: o.hit_frames,
      avg_confidence: o.avg_confidence,
      duplicate_count: o.duplicate_count || 0,
      created_at: o.created_at,
      pushed_at: o.pushed_at || null,
      escalation_due_at: o.escalation_due_at || null,
      verdict: o.verdict || null,
      verify: o.verify || null,
      closed_reason: o.closed_reason || null,
      timeline: o.timeline || [],
      pushes: []
    };
    return c;
  }

  const cases = [];

  cases.push(mkCase({
    id: 'C-2401', station_id: 'ST-E', event_type: 'overflow', status: 'pushed',
    hit_frames: 7, avg_confidence: 0.93, duplicate_count: 2,
    created_at: BACK(8), pushed_at: BACK(8), escalation_due_at: AHEAD(22),
    verdict: {
      incident_category: '容器满溢',
      summary: '儿童乐园旁垃圾桶已满，桶口溢出并散落于桶前地面。',
      notifications: {
        cleaner: '请前往三号楼南侧垃圾桶完成清运，清运后拍照回传。',
        property: '该点位 12 分钟内预计满溢，请关注清运时效。',
        grid: '该点位近三日重复满溢，建议核查投放高峰时段。'
      }
    },
    timeline: [
      tsLine(BACK(8), 'created', '边缘相机命中 7 帧，规则引擎建单', { hit_frames: 7 }),
      tsLine(BACK(8), 'pushed', '已推送至保洁员（app 通道，SLA 3s）', { channel: 'app' })
    ]
  }));

  cases.push(mkCase({
    id: 'C-2402', station_id: 'ST-A', event_type: 'overflow', status: 'acked',
    hit_frames: 5, avg_confidence: 0.88, duplicate_count: 1,
    created_at: BACK(22), pushed_at: BACK(21), acked_at: BACK(18), escalation_due_at: AHEAD(9),
    verdict: { incident_category: '容器满溢', summary: '东门垃圾房 2 号桶满溢，桶盖无法闭合。', notifications: { cleaner: '请清运东门垃圾房 2 号桶并拍照回传。', property: '点位负荷 86%，已安排清运。', grid: '关注该点位夜间投放。' } },
    timeline: [
      tsLine(BACK(22), 'created', '命中 5 帧，建单', {}),
      tsLine(BACK(21), 'pushed', '推送保洁员（app）', {}),
      tsLine(BACK(18), 'acked', '陈建国 接单，计时暂停待回传', { operator: '陈建国' })
    ]
  }));

  cases.push(mkCase({
    id: 'C-2403', station_id: 'ST-B', event_type: 'litter', status: 'new',
    hit_frames: 2, avg_confidence: 0.74,
    created_at: BACK(3),
    verdict: { incident_category: '地面散落', summary: '中心广场桶站旁出现纸屑与饮料瓶。', notifications: { cleaner: '请清理中心广场桶站周边地面。', property: '暂无紧急影响。', grid: '可结合巡查提醒投放规范。' } },
    timeline: [tsLine(BACK(3), 'created', '命中 2 帧，待研判', {})]
  }));

  cases.push(mkCase({
    id: 'C-2404', station_id: 'ST-C', event_type: 'mixed_waste', status: 'pushed',
    hit_frames: 4, avg_confidence: 0.81,
    created_at: BACK(12), pushed_at: BACK(12), escalation_due_at: AHEAD(18),
    verdict: { incident_category: '分类错误', summary: '西门分类亭可回收物桶内混入厨余垃圾。', notifications: { cleaner: '该点位由网格员处置。', property: '分类准确率下降，建议现场宣导。', grid: '请到西门分类亭劝导并记录。' } },
    timeline: [
      tsLine(BACK(12), 'created', '命中 4 帧，建单', {}),
      tsLine(BACK(12), 'pushed', '推送社区网格员（app）', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2405', station_id: 'ST-F', event_type: 'smoke', status: 'acked',
    hit_frames: 9, avg_confidence: 0.96, duplicate_count: 1,
    created_at: BACK(14), pushed_at: BACK(14), acked_at: BACK(11), escalation_due_at: AHEAD(16),
    verdict: { incident_category: '烟雾', summary: '食堂后门装卸区出现持续烟雾，疑似垃圾堆放阴燃。', notifications: { cleaner: '配合物业到场确认。', property: '请立即派员现场确认并留存影像。', grid: '同步社区安全员。' } },
    timeline: [
      tsLine(BACK(14), 'created', '命中 9 帧，P0 建单', {}),
      tsLine(BACK(14), 'pushed', '推送物业 + 网格员（app / wecom，SLA 5s）', {}),
      tsLine(BACK(11), 'acked', '李健 接单并到场', { operator: '李健' })
    ]
  }));

  cases.push(mkCase({
    id: 'C-2406', station_id: 'ST-C', event_type: 'dumping', status: 'verified',
    hit_frames: 6, avg_confidence: 0.9,
    created_at: BACK(95), pushed_at: BACK(94), acked_at: BACK(88), escalation_due_at: BACK(64),
    verify: { passed: true, score: 0.92, reason: '现场已清理，复检未再检出目标。' },
    verdict: { incident_category: '违规投放', summary: '西门分类亭外侧发现大件垃圾违规堆放。', notifications: { cleaner: '由网格员处置。', property: '已清理完毕。', grid: '已联系住户整改。' } },
    timeline: [
      tsLine(BACK(95), 'created', '建单', {}),
      tsLine(BACK(94), 'pushed', '推送网格员', {}),
      tsLine(BACK(88), 'acked', '赵磊 接单', {}),
      tsLine(BACK(70), 'handled', '回传现场照片，复检通过（0.92）', { score: 0.92 }),
      tsLine(BACK(70), 'verified', '工单转已核销，事件关闭', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2407', station_id: 'ST-B', event_type: 'overflow', status: 'rejected',
    hit_frames: 4, avg_confidence: 0.86,
    created_at: BACK(64), pushed_at: BACK(63), acked_at: BACK(58), escalation_due_at: AHEAD(6),
    verify: { passed: false, score: 0.41, reason: '复检仍检出桶口溢出，需继续整改。' },
    verdict: { incident_category: '容器满溢', summary: '中心广场桶站 1 号桶满溢。', notifications: { cleaner: '回传照片未通过复检，请继续清理后重新回传。', property: '该点位回退整改一次。', grid: '关注清运质量。' } },
    timeline: [
      tsLine(BACK(64), 'created', '建单', {}),
      tsLine(BACK(63), 'pushed', '推送保洁员', {}),
      tsLine(BACK(58), 'acked', '陈建国 接单', {}),
      tsLine(BACK(30), 'handled', '回传照片，复检未通过（0.41）', { score: 0.41 }),
      tsLine(BACK(30), 'rejected', '工单转回退整改，重新计时并再次推送', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2408', station_id: 'ST-D', event_type: 'litter', status: 'suppressed',
    hit_frames: 1, avg_confidence: 0.42,
    created_at: BACK(140),
    verdict: { incident_category: '误报', summary: '树影与地砖纹理被误判为落地垃圾，复核后抑制。', notifications: { cleaner: '无需处置。', property: '无需处置。', grid: '无需处置。' } },
    timeline: [
      tsLine(BACK(140), 'created', '单帧命中，置信度 0.42', {}),
      tsLine(BACK(140), 'suppressed', '研判判为误报，抑制建单', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2409', station_id: 'ST-C', event_type: 'mixed_waste', status: 'closed',
    hit_frames: 3, avg_confidence: 0.79,
    created_at: BACK(96), closed_reason: 'VLM 语义聚合并入 C-2406',
    verdict: { incident_category: '分类错误', summary: '与 C-2406 同一现场的混投行为，语义聚合。', notifications: {} },
    timeline: [tsLine(BACK(96), 'created', '建单后语义聚合并入 C-2406', {})]
  }));

  cases.push(mkCase({
    id: 'C-2410', station_id: 'ST-A', event_type: 'overflow', status: 'verified',
    hit_frames: 6, avg_confidence: 0.89,
    created_at: BACK(180), pushed_at: BACK(179), acked_at: BACK(172), escalation_due_at: BACK(149),
    verify: { passed: true, score: 0.88, reason: '清运到位，复检无溢出。' },
    verdict: { incident_category: '容器满溢', summary: '东门垃圾房 1 号桶满溢。', notifications: { cleaner: '请清运 1 号桶。', property: '已闭环。', grid: '无。' } },
    timeline: [
      tsLine(BACK(180), 'created', '建单', {}),
      tsLine(BACK(179), 'pushed', '推送保洁员', {}),
      tsLine(BACK(172), 'acked', '陈建国 接单', {}),
      tsLine(BACK(150), 'handled', '回传照片，复检通过（0.88）', {}),
      tsLine(BACK(150), 'verified', '工单转已核销', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2411', station_id: 'ST-A', event_type: 'dumping', status: 'escalated', level: 'P1',
    hit_frames: 12, avg_confidence: 0.87, duplicate_count: 3,
    created_at: BACK(18), pushed_at: BACK(18), escalation_due_at: AHEAD(12),
    verdict: { incident_category: '违规投放', summary: '东门垃圾房外连续多帧出现同一人员违规丢弃大件垃圾。', notifications: { cleaner: '由网格员处置。', property: '已升级，需现场介入。', grid: '请到场核实人员并留证。' } },
    timeline: [
      tsLine(BACK(18), 'created', '命中 12 帧，P2 建单', {}),
      tsLine(BACK(18), 'pushed', '推送网格员', {}),
      tsLine(BACK(15), 'escalated', '人工升级：同一人员反复投放，等级 P2 → P1', { reason: '同一人员反复投放' })
    ]
  }));

  cases.push(mkCase({
    id: 'C-2412', station_id: 'ST-E', event_type: 'litter', status: 'new',
    hit_frames: 2, avg_confidence: 0.7,
    created_at: BACK(1),
    verdict: { incident_category: '地面散落', summary: '儿童乐园长椅旁出现零食包装。', notifications: { cleaner: '请清理长椅周边。', property: '无。', grid: '无。' } },
    timeline: [tsLine(BACK(1), 'created', '命中 2 帧，待研判', {})]
  }));

  const at = (h, m) => { const d = new Date(NOW); d.setHours(h, m, 0, 0); return d.toISOString(); };

  cases.push(mkCase({
    id: 'C-2391', station_id: 'ST-B', event_type: 'overflow', status: 'verified',
    hit_frames: 4, avg_confidence: 0.9,
    created_at: at(7, 32), pushed_at: at(7, 32), acked_at: at(7, 41), escalation_due_at: at(8, 2),
    verify: { passed: true, score: 0.9, reason: '清运到位，复检无溢出。' },
    verdict: { incident_category: '容器满溢', summary: '中心广场桶站早高峰满溢。', notifications: { cleaner: '请清运中心广场桶站。', property: '已闭环。', grid: '早高峰投放集中。' } },
    timeline: [
      tsLine(at(7, 32), 'created', '命中 4 帧，建单', {}),
      tsLine(at(7, 33), 'pushed', '推送保洁员', {}),
      tsLine(at(7, 41), 'acked', '陈建国 接单', {}),
      tsLine(at(8, 6), 'handled', '回传照片，复检通过（0.90）', {}),
      tsLine(at(8, 6), 'verified', '工单转已核销', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2392', station_id: 'ST-D', event_type: 'litter', status: 'suppressed',
    hit_frames: 1, avg_confidence: 0.38,
    created_at: at(8, 18),
    verdict: { incident_category: '误报', summary: '车库坡道反光被误判为落地垃圾，研判抑制。', notifications: {} },
    timeline: [tsLine(at(8, 18), 'created', '单帧命中，置信度 0.38', {}), tsLine(at(8, 18), 'suppressed', '研判判为误报，抑制建单', {})]
  }));

  cases.push(mkCase({
    id: 'C-2393', station_id: 'ST-C', event_type: 'mixed_waste', status: 'verified',
    hit_frames: 5, avg_confidence: 0.84,
    created_at: at(9, 44), pushed_at: at(9, 45), acked_at: at(9, 52), escalation_due_at: at(10, 15),
    verify: { passed: true, score: 0.93, reason: '混投已分拣，复检通过。' },
    verdict: { incident_category: '分类错误', summary: '西门分类亭可回收桶混入厨余。', notifications: { cleaner: '由网格员处置。', property: '已闭环。', grid: '现场已宣导。' } },
    timeline: [
      tsLine(at(9, 44), 'created', '命中 5 帧，建单', {}),
      tsLine(at(9, 45), 'pushed', '推送网格员', {}),
      tsLine(at(9, 52), 'acked', '赵磊 接单', {}),
      tsLine(at(10, 21), 'handled', '回传照片，复检通过（0.93）', {}),
      tsLine(at(10, 21), 'verified', '工单转已核销', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2394', station_id: 'ST-E', event_type: 'overflow', status: 'verified',
    hit_frames: 6, avg_confidence: 0.87,
    created_at: at(10, 52), pushed_at: at(10, 53), acked_at: at(11, 1), escalation_due_at: at(11, 23),
    verify: { passed: true, score: 0.87, reason: '清运到位，复检无溢出。' },
    verdict: { incident_category: '容器满溢', summary: '儿童乐园旁午前满溢。', notifications: { cleaner: '请清运儿童乐园旁桶站。', property: '已闭环。', grid: '该点位频次建议上调。' } },
    timeline: [
      tsLine(at(10, 52), 'created', '命中 6 帧，建单', {}),
      tsLine(at(10, 53), 'pushed', '推送保洁员', {}),
      tsLine(at(11, 1), 'acked', '陈建国 接单', {}),
      tsLine(at(11, 31), 'handled', '回传照片，复检通过（0.87）', {}),
      tsLine(at(11, 31), 'verified', '工单转已核销', {})
    ]
  }));

  cases.push(mkCase({
    id: 'C-2395', station_id: 'ST-A', event_type: 'litter', status: 'suppressed',
    hit_frames: 1, avg_confidence: 0.44,
    created_at: at(11, 28),
    verdict: { incident_category: '误报', summary: '地砖阴影被误判为落地垃圾，研判抑制。', notifications: {} },
    timeline: [tsLine(at(11, 28), 'created', '单帧命中，置信度 0.44', {}), tsLine(at(11, 28), 'suppressed', '研判判为误报，抑制建单', {})]
  }));

  /* 推送台账 */
  const pushes = [];
  function push(caseId, channel, role, recipient, status, latency, offsetMin, detail) {
    const c = cases.find(x => x.id === caseId);
    const sent = c && c.pushed_at ? c.pushed_at : BACK(offsetMin);
    pushes.push({
      case_id: caseId, channel, role, role_name: ROLE[role], recipient,
      title: c ? c.station_name + ' · ' + c.event_name : '推送',
      body: c && c.verdict ? (c.verdict.notifications && c.verdict.notifications[role]) || c.verdict.summary : '',
      status, detail: detail || '', sent_at: sent, latency_ms: latency
    });
  }
  push('C-2401', 'app', 'cleaner', '陈建国', 'sent', 186, 8);
  push('C-2402', 'app', 'cleaner', '陈建国', 'acked', 214, 21);
  push('C-2404', 'app', 'grid', '赵磊', 'sent', 342, 12);
  push('C-2405', 'app', 'property', '李健', 'acked', 168, 14);
  push('C-2405', 'wecom', 'grid', '赵磊', 'sent', 486, 14);
  push('C-2406', 'app', 'grid', '赵磊', 'sent', 271, 94);
  push('C-2407', 'app', 'cleaner', '陈建国', 'sent', 233, 63);
  push('C-2407', 'app', 'cleaner', '陈建国', 'sent', 198, 30, '回退整改后重新推送');
  push('C-2410', 'app', 'cleaner', '陈建国', 'sent', 205, 179);
  push('C-2391', 'app', 'cleaner', '陈建国', 'sent', 221, 375);
  push('C-2393', 'app', 'grid', '赵磊', 'sent', 288, 252);
  push('C-2394', 'app', 'cleaner', '陈建国', 'sent', 197, 187);
  push('C-2411', 'app', 'grid', '赵磊', 'sent', 391, 18);
  push('C-2411', 'sms', 'property', '李健', 'failed', 0, 15, '运营商返回 502，第二通道重试未成功');

  /* 逐帧记录 */
  const frames = [
    { frame_id: 'F-98231', station_id: 'ST-E', station_name: '杏杨园垃圾房', ts: BACK(1), engine: 'http', infer_ms: 78, detections: [{ event_type: 'litter', event_name: '落地垃圾', confidence: 0.7, bbox: [0.41, 0.62, 0.55, 0.74] }], event_keys: ['litter'], fill_estimate: { value: 0.95, confidence: 0.9, method: 'vision' } },
    { frame_id: 'F-98230', station_id: 'ST-B', station_name: '曹杨一村桶站', ts: BACK(3), engine: 'http', infer_ms: 64, detections: [{ event_type: 'litter', event_name: '落地垃圾', confidence: 0.74, bbox: [0.22, 0.58, 0.36, 0.71] }], event_keys: ['litter'], fill_estimate: { value: 0.42, confidence: 0.86, method: 'vision' } },
    { frame_id: 'F-98229', station_id: 'ST-A', station_name: '曹杨三村垃圾房', ts: BACK(6), engine: 'http', infer_ms: 92, detections: [{ event_type: 'dumping', event_name: '人员违规投放', confidence: 0.87, bbox: [0.33, 0.4, 0.62, 0.86] }], event_keys: ['dumping'], fill_estimate: { value: 0.86, confidence: 0.93, method: 'vision' } },
    { frame_id: 'F-98228', station_id: 'ST-C', station_name: '曹杨四村分类亭', ts: BACK(12), engine: 'http', infer_ms: 71, detections: [{ event_type: 'mixed_waste', event_name: '混投错投', confidence: 0.81, bbox: [0.46, 0.44, 0.68, 0.72] }], event_keys: ['mixed_waste'], fill_estimate: { value: 0.63, confidence: 0.84, method: 'vision' } },
    { frame_id: 'F-98227', station_id: 'ST-F', station_name: '长风四村垃圾房', ts: BACK(14), engine: 'local', infer_ms: 148, detections: [{ event_type: 'smoke', event_name: '烟雾', confidence: 0.96, bbox: [0.18, 0.22, 0.72, 0.66] }], event_keys: ['smoke'], fill_estimate: { value: 0.55, confidence: 0.62, method: 'fusion' } },
    { frame_id: 'F-98226', station_id: 'ST-D', station_name: '枣阳园垃圾房', ts: BACK(26), engine: 'http', infer_ms: 58, detections: [], event_keys: [], fill_estimate: { value: 0.28, confidence: 0.8, method: 'vision' } },
    { frame_id: 'F-98225', station_id: 'ST-A', station_name: '曹杨三村垃圾房', ts: BACK(38), engine: 'http', infer_ms: 81, detections: [{ event_type: 'overflow', event_name: '垃圾桶满溢', confidence: 0.88, bbox: [0.3, 0.35, 0.74, 0.78] }], event_keys: ['overflow'], fill_estimate: { value: 0.86, confidence: 0.9, method: 'vision' } },
    { frame_id: 'F-98224', station_id: 'ST-E', station_name: '杏杨园垃圾房', ts: BACK(52), engine: 'http', infer_ms: 69, detections: [{ event_type: 'overflow', event_name: '垃圾桶满溢', confidence: 0.93, bbox: [0.36, 0.3, 0.7, 0.82] }], event_keys: ['overflow'], fill_estimate: { value: 0.95, confidence: 0.91, method: 'vision' } }
  ];

  /* 载荷时序（12 点） */
  const seriesBase = [
    { station_id: 'ST-A', station_name: '曹杨三村垃圾房', end: 0.86 },
    { station_id: 'ST-B', station_name: '曹杨一村桶站', end: 0.42 },
    { station_id: 'ST-C', station_name: '曹杨四村分类亭', end: 0.63 },
    { station_id: 'ST-E', station_name: '杏杨园垃圾房', end: 0.95 }
  ];
  const series = seriesBase.map(s => ({
    station_id: s.station_id,
    station_name: s.station_name,
    samples: Array.from({ length: 12 }, (_, i) => {
      const t = new Date(NOW - (11 - i) * 2 * 3600 * 1000).toISOString();
      const drift = s.end * (0.62 + i * 0.034);
      const jitter = ((i * 13 + s.station_id.charCodeAt(3)) % 7) / 100;
      return { t, v: Math.min(0.99, Math.round((drift + jitter - 0.03) * 100) / 100) };
    })
  }));

  const users = [
    { id: 'U-01', email: 'admin@demo.local', role: 'admin', role_name: '管理员', station_ids: ['ST-A', 'ST-B', 'ST-C', 'ST-D', 'ST-E', 'ST-F'], disabled: 0 },
    { id: 'U-02', email: 'property@demo.local', role: 'property', role_name: '物业', station_ids: ['ST-A', 'ST-B', 'ST-C', 'ST-D', 'ST-E', 'ST-F'], disabled: 0 },
    { id: 'U-03', email: 'cleaner@demo.local', role: 'cleaner', role_name: '保洁员', station_ids: ['ST-A', 'ST-B'], disabled: 0 },
    { id: 'U-04', email: 'grid@demo.local', role: 'grid', role_name: '社区网格员', station_ids: ['ST-C', 'ST-D'], disabled: 0 }
  ];

  const audits = [
    { ts: BACK(4), user: 'property@demo.local', role: 'property', action: 'ack', target: 'C-2405', detail: '接单（operator=李健）' },
    { ts: BACK(15), user: 'property@demo.local', role: 'property', action: 'escalate', target: 'C-2411', detail: '人工升级 P2 → P1' },
    { ts: BACK(21), user: 'cleaner@demo.local', role: 'cleaner', action: 'ack', target: 'C-2402', detail: '接单（operator=陈建国）' },
    { ts: BACK(30), user: 'cleaner@demo.local', role: 'cleaner', action: 'handle', target: 'C-2407', detail: '回传照片，复检未通过' },
    { ts: BACK(70), user: 'grid@demo.local', role: 'grid', action: 'handle', target: 'C-2406', detail: '回传照片，复检通过' },
    { ts: BACK(96), user: 'admin@demo.local', role: 'admin', action: 'stations.fill', target: 'ST-C', detail: '人工满溢校准 0.63' },
    { ts: BACK(150), user: 'cleaner@demo.local', role: 'cleaner', action: 'handle', target: 'C-2410', detail: '回传照片，复检通过' },
    { ts: BACK(240), user: 'admin@demo.local', role: 'admin', action: 'stations.stream.stop', target: 'ST-D', detail: '停流（临时检修）' }
  ];

  /* ---------- 派生统计（由演示工单计算，保证内部一致） ---------- */

  const OPEN_STATES = ['new', 'reviewed', 'pushed', 'acked', 'rejected', 'escalated'];

  function openCasesFor(stationId) {
    return cases.filter(c => c.station_id === stationId && OPEN_STATES.includes(c.status)).length;
  }

  function stationView(s) {
    return Object.assign({}, s, { open_cases: openCasesFor(s.id) });
  }

  function hourly() {
    const arr = new Array(24).fill(0);
    const today = new Date(NOW).toDateString();
    cases.forEach(c => {
      const d = new Date(c.created_at);
      if (d.toDateString() === today) arr[d.getHours()] += 1;
    });
    return arr;
  }

  function summary() {
    const h = hourly();
    const today = new Date(NOW).toDateString();
    const todayCases = cases.filter(c => new Date(c.created_at).toDateString() === today).length;
    const classMap = {};
    cases.forEach(c => {
      const k = c.event_type;
      if (!classMap[k]) classMap[k] = { event_type: k, event_name: c.event_name, count: 0, sum: 0 };
      classMap[k].count += 1;
      classMap[k].sum += c.avg_confidence;
    });
    const class_stats = Object.values(classMap).map(x => ({
      event_type: x.event_type, event_name: x.event_name, count: x.count,
      avg_confidence: Math.round((x.sum / x.count) * 100) / 100
    }));
    const status_counts = {};
    cases.forEach(c => { status_counts[c.status] = (status_counts[c.status] || 0) + 1; });
    const level_counts = {};
    cases.forEach(c => { level_counts[c.level] = (level_counts[c.level] || 0) + 1; });
    const lat = pushes.filter(p => p.latency_ms > 0).map(p => p.latency_ms);
    const avg = lat.length ? Math.round(lat.reduce((a, b) => a + b, 0) / lat.length) : 0;
    return {
      date: new Date(NOW).toISOString().slice(0, 10),
      hourly_cases: h,
      class_stats,
      status_counts,
      level_counts,
      total_cases: cases.length,
      today_cases: todayCases,
      push_total: pushes.length,
      push_avg_ms: avg,
      verified: cases.filter(c => c.status === 'verified').length,
      suppressed: cases.filter(c => c.status === 'suppressed').length
    };
  }

  function metrics() {
    const sum = summary();
    const online = stations.filter(s => s.online).length;
    const inferred = frames.map(f => f.infer_ms);
    const verified = cases.filter(c => c.status === 'verified').length;
    const rejected = cases.filter(c => c.status === 'rejected').length;
    const lat = pushes.filter(p => p.latency_ms > 0).map(p => p.latency_ms).sort((a, b) => a - b);
    const p95 = lat.length ? lat[Math.min(lat.length - 1, Math.floor(lat.length * 0.95))] : 0;
    return {
      edge: {
        stations: stations.length,
        online,
        avg_fps: 2,
        avg_infer_ms: Math.round(inferred.reduce((a, b) => a + b, 0) / inferred.length),
        frames_total: 12480 + frames.length,
        frames_today: 1820,
        backlog: 14,
        detector: 'http'
      },
      intel: {
        reviewer: 'vlm-review-1',
        reviewed: cases.length,
        suppressed: sum.suppressed,
        suppression_rate: cases.length ? Math.round((sum.suppressed / cases.length) * 100) / 100 : 0,
        cases_by_level: sum.level_counts,
        cases_by_type: sum.class_stats.reduce((o, x) => { o[x.event_type] = x.count; return o; }, {})
      },
      ops: {
        push_total: sum.push_total,
        push_avg_ms: sum.push_avg_ms,
        push_p95_ms: p95,
        verify_pass: verified,
        verify_fail: rejected,
        verify_rate: (verified + rejected) ? Math.round((verified / (verified + rejected)) * 100) / 100 : 0
      },
      sla_targets: { P0: 5, P1: 3, P2: 3, escalate_seconds: 1800 }
    };
  }

  const detector = {
    engine: 'http',
    mode: 'http',
    model: 'ecoscout-yolo-v3',
    device: 'cuda:0',
    quant: 'fp16',
    external: { url: 'http://detector.internal:8081', healthy: true, p50_ms: 64, p95_ms: 118 },
    labels: ['overflow', 'litter', 'mixed_waste', 'dumping', 'smoke', 'fire']
  };

  const reviewer = {
    reviewer: { engine: 'vlm-review-1' },
    verifier: { engine: 'vlm-verify-1', re_detect: true, vlm: true },
    tracker: { engine: 'iou', available: true, iou_match_threshold: 0.35, max_age_seconds: 45 },
    cooldown: { engine: 'local', source: 'config', scale: 0.05, table: 'cooldown_v1', raw_table: 'ecoscout-15m' }
  };

  const edge = () => ({
    target_fps: 2,
    stations: stations.map(s => ({
      station_id: s.id,
      station_name: s.name,
      online: s.online,
      frames: s.online ? 12480 + Math.round(s.fill_ratio * 400) : 0,
      fps: s.online ? 2 : 0,
      sample_fps: s.online ? 2 : 0,
      infer_ms_avg: s.online ? 58 + Math.round(s.fill_ratio * 40) : 0,
      backlog: s.online ? 0 : 14,
      last_frame_at: s.online ? BACK(1) : BACK(37)
    })),
    backlog_total: stations.filter(s => !s.online).reduce((a, s) => a + 14, 0)
  });

  const streams = () => stations.map(s => ({
    station_id: s.id,
    state: s.online ? 'running' : 'error',
    frames: s.online ? 12480 : 0,
    reader_fps: s.online ? 2 : 0,
    reconnects: s.online ? 0 : 3,
    last_error: s.online ? null : 'RTSP 连接超时（5s），指数退避重连中'
  }));

  function predictions() {
    return {
      threshold: 0.9,
      method: 'linear-fit',
      predictions: stations.map(s => ({
        station_id: s.id,
        station_name: s.name,
        current_fill: s.fill_ratio,
        slope_per_hour: Math.round((0.002 + s.fill_ratio * 0.012) * 10000) / 10000,
        eta_minutes: s.eta_minutes,
        predicted_full_at: AHEAD(s.eta_minutes),
        confidence: Math.round((0.72 + s.fill_ratio * 0.2) * 100) / 100,
        lat: s.lat,
        lng: s.lng
      })).sort((a, b) => a.eta_minutes - b.eta_minutes)
    };
  }

  function plan() {
    const p = predictions().predictions.slice(0, 4);
    let dist = 0;
    const stops = p.map((x, i) => {
      const d = 1.6 + i * 1.1;
      dist += d;
      return {
        order: i + 1,
        station_id: x.station_id,
        station_name: x.station_name,
        eta_minutes: x.eta_minutes,
        predicted_full_at: x.predicted_full_at,
        distance_km: Math.round(d * 10) / 10,
        urgency: i < 2 ? '高' : i < 4 ? '中' : '低'
      };
    });
    const estimated = Math.round(dist * 6 + stops.length * 8);
    const baseline = Math.round(estimated * 1.44);
    return {
      created_at: new Date(NOW).toISOString(),
      solver: 'ortools-cvrptw',
      stops,
      total_distance_km: Math.round(dist * 10) / 10,
      estimated_minutes: estimated,
      baseline_minutes: baseline,
      saved_minutes: baseline - estimated,
      note: '按满溢预测排序，优先处理 15 分钟内满溢点位。'
    };
  }

  let lastPlan = plan();
  const planHistory = [
    { created_at: BACK(300), total_distance_km: 11.8, estimated_minutes: 92, baseline_minutes: 132, saved_minutes: 40, stops: 4 },
    { created_at: BACK(1740), total_distance_km: 13.6, estimated_minutes: 104, baseline_minutes: 146, saved_minutes: 42, stops: 5 },
    { created_at: BACK(3180), total_distance_km: 10.4, estimated_minutes: 84, baseline_minutes: 120, saved_minutes: 36, stops: 3 }
  ];

  function overview() {
    return {
      server_time: new Date(NOW).toISOString(),
      started_at: BACK(2880),
      stations: stations.map(stationView),
      stats: {
        cases: cases.length,
        open_cases: cases.filter(c => OPEN_STATES.includes(c.status)).length,
        stations_online: stations.filter(s => s.online).length,
        avg_fill: Math.round((stations.reduce((a, s) => a + s.fill_ratio, 0) / stations.length) * 100) / 100
      },
      cases: cases.filter(c => OPEN_STATES.includes(c.status)),
      active_events: activeEvents(),
      pushes: pushes.slice(-6).reverse(),
      frames: frames.slice(0, 4),
      detector,
      solver: 'ortools-cvrptw',
      taxonomy: { events: Object.keys(EVENT), levels: ['P0', 'P1', 'P2'], roles: Object.keys(ROLE) }
    };
  }

  function activeEvents() {
    const m = {};
    cases.forEach(c => {
      if (!OPEN_STATES.includes(c.status)) return;
      const k = c.station_id + '|' + c.event_type;
      if (!m[k]) m[k] = { station_id: c.station_id, station_name: c.station_name, event_type: c.event_type, event_name: c.event_name, hits: 0, sum: 0, since: c.created_at, level: c.level };
      m[k].hits += c.hit_frames;
      m[k].sum += c.avg_confidence * c.hit_frames;
      if (c.created_at < m[k].since) m[k].since = c.created_at;
    });
    const active = Object.values(m).map(x => ({
      station_id: x.station_id, station_name: x.station_name, event_type: x.event_type, event_name: x.event_name,
      hits: x.hits, avg_confidence: Math.round((x.sum / x.hits) * 100) / 100, since: x.since, level: x.level
    }));
    return { active, recent: [] };
  }

  function digest() {
    const sum = summary();
    const top = sum.class_stats.slice(0, 3).map(x => x.event_name + '（' + x.count + ' 单，平均置信 ' + x.avg_confidence + '）');
    return {
      date: new Date(NOW).toISOString().slice(0, 10),
      generated_at: new Date(NOW).toISOString(),
      source: 'vlm',
      summary: '当日共生成 ' + cases.length + ' 张工单，其中满溢类占多数，集中在东门垃圾房与儿童乐园旁两个高频点位；烟雾工单已由物业到场确认，未升级为火情。推送通道除一条短信回执失败外均正常。',
      top_issues: top,
      suggestions: [
        '对儿童乐园旁点位增加午间清运频次，当前负荷 95%，预测 12 分钟内满溢。',
        '西门分类亭混投集中在 17:00–19:00，建议该时段安排网格员现场宣导。',
        '食堂后门边缘节点离线，积压 14 帧，需检查 RTSP 链路后补传。'
      ],
      totals: { cases: cases.length, verified: sum.verified, suppressed: sum.suppressed, push_avg_ms: sum.push_avg_ms }
    };
  }

  /* ---------- 演示接口路由 ---------- */

  function findCase(id) { return cases.find(c => c.id === id); }

  function closed(status) { return ['verified', 'rejected', 'suppressed', 'closed'].includes(status); }

  const handlers = [
    ['GET', /^\/health$/, () => ({ status: 'ok', app: 'huitong-api', version: '1.4.0-demo', stations: stations.length, reviewer: reviewer.reviewer.engine, db: 'sqlite' })],
    ['GET', /^\/meta$/, () => ({ events: EVENT, levels: ['P0', 'P1', 'P2'], roles: ROLE, sla_targets: { P0: 5, P1: 3, P2: 3 } })],
    ['GET', /^\/detector$/, () => detector],
    ['GET', /^\/reviewer$/, () => reviewer],
    ['GET', /^\/stations$/, () => stations.map(stationView)],
    ['GET', /^\/stations\/([^/]+)$/, m => {
      const s = stations.find(x => x.id === m[1]);
      if (!s) throw new ApiError('站点不存在', 404);
      return stationView(s);
    }],
    ['POST', /^\/stations\/([^/]+)\/fill$/, (m, body) => {
      const s = stations.find(x => x.id === m[1]);
      if (!s) throw new ApiError('站点不存在', 404);
      const v = body && typeof body.fill_ratio === 'number' ? body.fill_ratio : null;
      if (v === null || v < 0 || v > 1) throw new ApiError('fill_ratio 需为 0–1', 400);
      s.fill_ratio = Math.round(v * 100) / 100;
      audits.unshift({ ts: new Date().toISOString(), user: 'demo@local', role: 'property', action: 'stations.fill', target: s.id, detail: '人工满溢校准 ' + s.fill_ratio + (body.note ? '，备注：' + body.note : '') });
      return stationView(s);
    }],
    ['POST', /^\/stations\/([^/]+)\/edge\/(offline|online|flush)$/, (m) => {
      const s = stations.find(x => x.id === m[1]);
      if (!s) throw new ApiError('站点不存在', 404);
      if (m[2] === 'offline') { s.online = false; return { station_id: s.id, online: false, backlog: 1 }; }
      if (m[2] === 'online') { s.online = true; return { station_id: s.id, online: true, backlog: 0 }; }
      s.online = true;
      return { station_id: s.id, replayed_frames: 14 };
    }],
    ['POST', /^\/stations\/([^/]+)\/stream\/(start|stop)$/, (m) => {
      const s = stations.find(x => x.id === m[1]);
      if (!s) throw new ApiError('站点不存在', 404);
      s.online = m[2] === 'start';
      return { station_id: s.id, state: s.online ? 'running' : 'stopped' };
    }],
    ['GET', /^\/edge\/status$/, () => edge()],
    ['GET', /^\/streams$/, () => streams()],
    ['GET', /^\/frames$/, (m, b, q) => frames.slice(0, Number(q.get('limit') || 20))],
    ['POST', /^\/detections$/, (m, body) => {
      if (!body || !body.station_id) throw new ApiError('station_id 必填', 422);
      const s = stations.find(x => x.id === body.station_id);
      if (!s) throw new ApiError('站点不存在', 404);
      if (body.image_base64 && String(body.image_base64).length > 8000000) throw new ApiError('图片过大', 413);
      const fill = typeof body.fill_ratio === 'number' ? body.fill_ratio : s.fill_ratio;
      const hasImage = !!body.image_base64;
      const det = hasImage
        ? [{ event_type: 'overflow', event_name: '垃圾桶满溢', confidence: 0.9, bbox: [0.32, 0.3, 0.71, 0.8] }]
        : [];
      return {
        station_id: s.id,
        engine: 'http',
        infer_ms: hasImage ? 84 : 61,
        bins: [{ index: 1, fill_ratio: fill }],
        fill_estimate: { value: fill, confidence: 0.88, method: 'vision' },
        station_fill_ratio: fill,
        detections: det,
        decisions: det.length ? [{ event_type: 'overflow', level: 'P1', action: '建单并推送保洁员', reason: '同一目标命中多帧，超过置信阈值' }] : [{ action: '忽略', reason: '未检出目标或置信度低于阈值' }],
        cases: det.length ? [{ id: 'C-' + (++seq), event_type: 'overflow', status: 'pushed' }] : []
      };
    }],
    ['GET', /^\/events$/, () => activeEvents()],
    ['GET', /^\/cases$/, (m, b, q) => {
      let list = cases.slice();
      const st = q.get('status');
      if (st && st !== 'all') {
        if (st === 'open') list = list.filter(c => OPEN_STATES.includes(c.status));
        else if (st === 'reviewed') list = list.filter(c => ['reviewed', 'pushed', 'acked', 'verified'].includes(c.status));
        else if (st === 'resolved') list = list.filter(c => ['verified', 'closed', 'suppressed'].includes(c.status));
        else list = list.filter(c => c.status === st);
      }
      const sid = q.get('station_id');
      if (sid) list = list.filter(c => c.station_id === sid);
      const et = q.get('event_type');
      if (et) list = list.filter(c => c.event_type === et);
      const role = q.get('role');
      if (role) list = list.filter(c => c.role === role);
      const limit = Number(q.get('limit') || 100);
      list.sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
      return { total: list.length, cases: list.slice(0, limit) };
    }],
    ['GET', /^\/cases\/export$/, (m, b, q) => {
      let list = cases.slice();
      const sid = q.get('station_id');
      if (sid) list = list.filter(c => c.station_id === sid);
      const head = ['工单编号', '站点', '事件', '等级', '状态', '处置角色', '责任人', '命中帧', '平均置信', '重复合并', '上报时间', '推送时间', '升级时限', '核销结果'];
      const rows = list.map(c => [c.id, c.station_name, c.event_name, c.level, c.status_name, c.role_name, c.assignee, c.hit_frames, c.avg_confidence, c.duplicate_count, tsFull(c.created_at), tsFull(c.pushed_at), tsFull(c.escalation_due_at), c.verify ? (c.verify.passed ? '通过 ' + c.verify.score : '未通过 ' + c.verify.score) : '—']);
      return [head].concat(rows).map(r => r.map(v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"').join(',')).join('\r\n');
    }],
    ['GET', /^\/cases\/([^/]+)$/, m => {
      const c = findCase(m[1]);
      if (!c) throw new ApiError('工单不存在', 404);
      const cp = Object.assign({}, c, { pushes: pushes.filter(p => p.case_id === c.id) });
      return cp;
    }],
    ['POST', /^\/cases\/([^/]+)\/ack$/, (m, body) => {
      const c = findCase(m[1]);
      if (!c) throw new ApiError('工单不存在', 404);
      if (closed(c.status) || c.status === 'acked') throw new ApiError('工单已闭环或已接单', 409);
      c.status = 'acked'; c.status_name = STATUS.acked;
      c.timeline.push(tsLine(new Date().toISOString(), 'acked', ((body && body.operator) || '演示用户') + ' 接单', body || {}));
      pushes.unshift({ case_id: c.id, channel: 'app', role: c.role, role_name: c.role_name, recipient: c.assignee, title: c.station_name + ' · ' + c.event_name, body: '接单确认', status: 'acked', detail: '', sent_at: new Date().toISOString(), latency_ms: 0 });
      audits.unshift({ ts: new Date().toISOString(), user: 'demo@local', role: c.role, action: 'ack', target: c.id, detail: '接单（operator=' + ((body && body.operator) || '—') + '）' });
      return c;
    }],
    ['POST', /^\/cases\/([^/]+)\/handle$/, (m, body) => {
      const c = findCase(m[1]);
      if (!c) throw new ApiError('工单不存在', 404);
      if (closed(c.status)) throw new ApiError('工单已闭环', 409);
      if (!body || !body.photo_base64) throw new ApiError('photo_base64 必填', 422);
      if (String(body.photo_base64).length > 8000000) throw new ApiError('图片过大', 413);
      if (body.note && String(body.note).length > 200) throw new ApiError('note 超过 200 字', 422);
      const score = c.id === 'C-2407' ? 0.47 : 0.91;
      const passed = c.id !== 'C-2407';
      c.verify = { passed, score, reason: passed ? '现场已清理，复检未再检出目标。' : '复检仍检出桶口溢出，需继续整改。' };
      c.status = passed ? 'verified' : 'rejected';
      c.status_name = STATUS[c.status];
      c.timeline.push(tsLine(new Date().toISOString(), 'handled', '回传处置照片，复检' + (passed ? '通过' : '未通过') + '（' + score + '）', { score, note: body.note || '' }));
      c.timeline.push(tsLine(new Date().toISOString(), passed ? 'verified' : 'rejected', passed ? '工单转已核销' : '工单转回退整改，重新计时并再次推送', {}));
      audits.unshift({ ts: new Date().toISOString(), user: 'demo@local', role: c.role, action: 'handle', target: c.id, detail: '回传照片，复检' + (passed ? '通过' : '未通过') });
      return { case_id: c.id, passed, score, reason: c.verify.reason, case: { status: c.status } };
    }],
    ['POST', /^\/cases\/([^/]+)\/escalate$/, (m, body) => {
      const c = findCase(m[1]);
      if (!c) throw new ApiError('工单不存在', 404);
      if (closed(c.status)) throw new ApiError('工单已闭环', 409);
      const next = c.level === 'P2' ? 'P1' : 'P0';
      const prev = c.level;
      c.level = next;
      c.level_name = next === 'P0' ? '紧急' : '高';
      c.status = 'escalated'; c.status_name = STATUS.escalated;
      const newRole = next === 'P0' ? 'property' : 'grid';
      c.role = newRole; c.role_name = ROLE[newRole];
      c.timeline.push(tsLine(new Date().toISOString(), 'escalated', '人工升级 ' + prev + ' → ' + next + (body && body.reason ? '：' + body.reason : ''), body || {}));
      c.escalation_due_at = AHEAD(30);
      audits.unshift({ ts: new Date().toISOString(), user: 'demo@local', role: 'property', action: 'escalate', target: c.id, detail: prev + ' → ' + next });
      return c;
    }],
    ['GET', /^\/pushes$/, (m, b, q) => {
      let list = pushes.slice();
      const cid = q.get('case_id');
      if (cid) list = list.filter(p => p.case_id === cid);
      return list.slice(0, Number(q.get('limit') || 50));
    }],
    ['GET', /^\/reports\/summary$/, () => summary()],
    ['GET', /^\/reports\/digest$/, () => digest()],
    ['GET', /^\/dispatch\/predictions$/, () => predictions()],
    ['POST', /^\/dispatch\/plan$/, () => { lastPlan = plan(); planHistory.unshift({ created_at: lastPlan.created_at, total_distance_km: lastPlan.total_distance_km, estimated_minutes: lastPlan.estimated_minutes, baseline_minutes: lastPlan.baseline_minutes, saved_minutes: lastPlan.saved_minutes, stops: lastPlan.stops.length }); return lastPlan; }],
    ['GET', /^\/dispatch\/plans$/, (m, b, q) => planHistory.slice(0, Number(q.get('limit') || 10))],
    ['GET', /^\/dispatch\/series$/, (m, b, q) => ({ series: series.slice(0, Number(q.get('limit') || 10)) })],
    ['GET', /^\/overview$/, () => overview()],
    ['GET', /^\/metrics$/, () => metrics()],
    ['GET', /^\/users$/, () => users],
    ['GET', /^\/audit\/logs$/, (m, b, q) => audits.slice(0, Number(q.get('limit') || 50))]
  ];

  const accounts = {
    'admin@demo.local': { password: 'Admin@12345', role: 'admin', station_ids: ['ST-A', 'ST-B', 'ST-C', 'ST-D', 'ST-E', 'ST-F'] },
    'property@demo.local': { password: 'Property@123', role: 'property', station_ids: ['ST-A', 'ST-B', 'ST-C', 'ST-D', 'ST-E', 'ST-F'] },
    'cleaner@demo.local': { password: 'Cleaner@123', role: 'cleaner', station_ids: ['ST-A', 'ST-B'] },
    'grid@demo.local': { password: 'Grid@123', role: 'grid', station_ids: ['ST-C', 'ST-D'] }
  };

  function handle(method, path, body, opts) {
    const qi = path.indexOf('?');
    const p = qi >= 0 ? path.slice(0, qi) : path;
    const q = new URLSearchParams(qi >= 0 ? path.slice(qi + 1) : '');

    if (p === '/auth/jwt/login' && method === 'POST') {
      const form = new URLSearchParams(typeof body === 'string' ? body : '');
      const u = form.get('username');
      const pw = form.get('password');
      const acc = accounts[u];
      if (!acc || acc.password !== pw) throw new ApiError('用户名或密码错误', 401);
      return { access_token: 'demo.' + btoa(u).replace(/=/g, ''), token_type: 'bearer' };
    }
    if (p === '/auth/me' && method === 'GET') {
      const u = API.user || 'property@demo.local';
      const acc = accounts[u] || accounts['property@demo.local'];
      return {
        id: 'U-' + u.slice(0, 3),
        email: u,
        role: acc.role,
        role_name: ROLE[acc.role],
        community: 'C-001',
        station_ids: acc.station_ids
      };
    }

    for (const [m, re, fn] of handlers) {
      if (m !== method) continue;
      const hit = re.exec(p);
      if (hit) return fn(hit, body, q, opts);
    }
    throw new ApiError('演示数据未覆盖该接口：' + method + ' ' + p, 404);
  }

  return { handle, accounts, cases, stations, users, audits, get lastPlan() { return lastPlan; }, findCase };
})();
