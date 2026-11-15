import sys
sys.path.insert(0, "src")

from evidence.ocr_extractor import extract
from evidence.evidence_builder import validate

# ===== 测试 1：正常读取（伪造一个合法 PNG）=====
print("=" * 50)
print("测试 1：正常图片读取")
print("=" * 50)

def fake_read_success(material_id):
    # 最小合法 PNG（1x1 透明）
    png = bytes([
        0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a,
        0x00,0x00,0x00,0x0d,0x49,0x48,0x44,0x52,
        0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x01,
        0x08,0x06,0x00,0x00,0x00,0x1f,0x15,0xc4,
        0x89,0x00,0x00,0x00,0x0a,0x49,0x44,0x41,
        0x54,0x78,0x01,0x00,0x01,0x00,0x00,0x00,
        0x00,0x00,0x00,0x00,0x00,0x49,0x45,0x4e,
        0x44,0xae,0x42,0x60,0x82,
    ])
    return {"success": True, "bytes": png, "content_type": "image/png", "error_code": None, "error_msg": None}

context = {"material_id": "r014_page_3", "page_index": 3}

result = extract(context, fake_read_success)
errors = validate(result, context)

print("execution_status:", result.get("execution_status"))
print("fact status:", result["facts"][0]["status"] if result.get("facts") else "N/A")
print("evidence 数量:", len(result.get("evidence", [])))
print("✅ 自检通过" if not errors else "❌ 自检失败: " + str(errors))

# ===== 测试 2：读取失败 =====
print("\n" + "=" * 50)
print("测试 2：读取失败（timeout）")
print("=" * 50)

def fake_read_fail(material_id):
    return {"success": False, "bytes": None, "content_type": None, "error_code": "timeout", "error_msg": "timeout"}

result2 = extract(context, fake_read_fail)
errors2 = validate(result2, context)
print("execution_status:", result2.get("execution_status"))
print("error_code:", result2.get("error_code"))
print("facts 为空:", len(result2.get("facts", [])) == 0)
print("✅ 自检通过" if not errors2 else "❌ 自检失败")

# ===== 测试 3：损坏文件 =====
print("\n" + "=" * 50)
print("测试 3：损坏文件")
print("=" * 50)

def fake_read_corrupt(material_id):
    return {"success": True, "bytes": b"not an image!!!", "content_type": "unknown", "error_code": None, "error_msg": None}

result3 = extract(context, fake_read_corrupt)
errors3 = validate(result3, context)
print("execution_status:", result3.get("execution_status"))
print("error_code:", result3.get("error_code"))
print("✅ 自检通过" if not errors3 else "❌ 自检失败")

print("\n" + "=" * 50)
print("阶段 2 测试完成")