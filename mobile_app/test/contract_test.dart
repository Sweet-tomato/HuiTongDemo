import 'package:flutter_test/flutter_test.dart';
import 'package:huitong_edge/core/api_client.dart';
import 'package:huitong_edge/core/models.dart';

/// 只测纯函数与反序列化：这两处错了不会有编译报错，只会在现场连不上网
/// 或者字段错位时表现出来，是最值得用测试钉住的部分。
void main() {
  group('ApiClient.normalizeBase', () {
    test('裸地址补 http 与 /api/v1', () {
      expect(ApiClient.normalizeBase('192.168.1.20:8020'), 'http://192.168.1.20:8020/api/v1');
    });

    test('尾部斜杠被收敛', () {
      expect(ApiClient.normalizeBase('http://10.0.0.2:8020/'), 'http://10.0.0.2:8020/api/v1');
    });

    test('已带前缀时不重复追加', () {
      expect(
        ApiClient.normalizeBase('https://demo.example.com/api/v1'),
        'https://demo.example.com/api/v1',
      );
      expect(
        ApiClient.normalizeBase('https://demo.example.com/api/v1/'),
        'https://demo.example.com/api/v1',
      );
    });

    test('空串返回空串，调用方据此判断未配置', () {
      expect(ApiClient.normalizeBase('   '), '');
    });
  });

  group('反序列化', () {
    test('工单缺字段时不抛异常，等级用于排序', () {
      final c = WorkCase.fromMap({
        'id': 'c1',
        'station_id': 's1',
        'title': '散落垃圾',
        'level': 'high',
        'created_at': '2026-11-27T10:00:00',
      });
      expect(c.id, 'c1');
      expect(c.levelRank, 0);
      expect(c.hitFrames, 0);
      expect(c.avgConfidence, 0);
      expect(c.createdTime, isNotNull);
    });

    test('端侧检测框按类别映射中文名', () {
      final d = EdgeDetection.fromMap({
        'cls': 2,
        'conf': 0.83,
        'x1': 0.1,
        'y1': 0.2,
        'x2': 0.3,
        'y2': 0.4,
        'members': 3,
      });
      expect(d.label, '溢出');
      expect(d.members, 3);
      expect(d.area, closeTo(0.04, 1e-6));
    });
  });
}
