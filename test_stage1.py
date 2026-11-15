import sys
sys.path.insert(0, "src")

from evidence import mock_extract, validate

# 测试 4 个场景
scenarios = ["r014_ok", "r014_bad_date", "r014_unreadable", "r014_error"]

for scenario in scenarios:
    context = {
        "material_id": "r014_page_3",
        "page_index": 3,
        "scenario": scenario,
    }

    # read_material 是个假函数，mock 里不会真正调用它
    def fake_read(*args, **kwargs):
        return None

    result = mock_extract(context, fake_read)
    errors = validate(result, context)

    print(f"\n{'='*50}")
    print(f"场景: {scenario}")
    print(f"execution_status: {result['execution_status']}")
    print(f"facts 数量: {len(result['facts'])}")
    print(f"evidence 数量: {len(result['evidence'])}")
    if result['facts']:
        print(f"第一个 fact status: {result['facts'][0]['status']}")
        print(f"第一个 fact value: {result['facts'][0]['value']}")

    if errors:
        print(f"❌ 自检失败 ({len(errors)} 个错误):")
        for e in errors:
            print(f"   - {e}")
    else:
        print("✅ 自检通过")