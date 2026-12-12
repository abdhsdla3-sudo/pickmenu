-- 검수용 가상 메뉴. 적용 전에 해당 환경의 스키마를 준비한다.
INSERT OR IGNORE INTO catalog (id, data) VALUES
  ('DEMO_1', '{"name":"두부덮밥","standard_menu_id":"DEMO_1","category":"밥·덮밥","components":["두부덮밥"],"spice":"mild","soup":"no","nutrition":null,"regions":{"수원시":{"reviews":8,"stores":2}}}'),
  ('DEMO_2', '{"name":"김치찌개","standard_menu_id":"DEMO_2","category":"찌개","components":["김치찌개"],"spice":"hot","soup":"yes","nutrition":null,"regions":{"수원시":{"reviews":12,"stores":3}}}'),
  ('DEMO_3', '{"name":"들기름막국수","standard_menu_id":"DEMO_3","category":"면","components":["들기름막국수"],"spice":"mild","soup":"no","nutrition":null,"regions":{"수원시":{"reviews":10,"stores":2}}}');
