"""阶段 3 验收测试。"""
import sys
sys.path.insert(0, "src")

from PIL import Image, ImageDraw, ImageFont
import io

from evidence.ocr_extractor import extract
from evidence.evidence_builder import validate


def make_test_image(text: str, width=500, height=120) -> bytes:
    img = Image.new("RGB", (width, height), color="white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except:
        font = ImageFont.load_default()
    draw.text((20, 40), text, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def run_test(name, image_bytes, expected_status, expected_value=None):
    print(f"\n{'='*50}")
    print(f"  {name}")
    print(f"{'='*50}")

    def fake_read(mid):
        return {"success": True, "bytes": image_bytes, "content_type": "image/png", "error_code": None, "error_msg": None}

    context = {"material_id": "r014_test", "page_index": 1}
    result = extract(context, fake_read)
    errors = validate(result, context)

    print(f"  execution_status: {result.get('execution_status')}")
    facts = result.get("facts", [])
    if facts:
        f = facts[0]
        print(f"  fact status:      {f['status']}")
        print(f"  fact value:       {f['value']}")
        status_ok = f["status"] == expected_status
        if expected_value:
            value_ok = f.get("value") == expected_value
            print(f"  value match:      {'✅' if value_ok else '❌'} (expected {expected_value})")
        else:
            value_ok = True
    else:
        status_ok = expected_status == "error" and result.get("execution_status") == "error"
        value_ok = True
        print(f"  facts: (empty), status match: {'✅' if status_ok else '❌'}")

    print(f"  self-check:       {'✅ pass' if not errors else '❌ ' + str(errors)}")
    return status_ok and value_ok


# 测试 1：合法闰日
img1 = make_test_image("batch: 20320229-753")
ok1 = run_test("测试 1：合法闰日 20320229-753", img1, "observed", "20320229-753")

# 测试 2：非法日期
img2 = make_test_image("batch: 20310229-753")
ok2 = run_test("测试 2：非法日期 20310229-753", img2, "observed", "20310229-753")

# 测试 3：流水号短
img3 = make_test_image("batch: 20320229-75")
ok3 = run_test("测试 3：流水号短 20320229-75", img3, "observed", "20320229-75")

# 测试 4：遮挡（空白图）
blank = Image.new("RGB", (400, 100), color="white")
buf4 = io.BytesIO()
blank.save(buf4, format="PNG")
ok4 = run_test("测试 4：遮挡（空白图）", buf4.getvalue(), "unreadable")

# 测试 5：读取失败
def fake_read_fail(mid):
    return {"success": False, "bytes": None, "content_type": None, "error_code": "timeout", "error_msg": "timeout"}

print(f"\n{'='*50}")
print("  测试 5：读取失败 → error")
print(f"{'='*50}")
result5 = extract({"material_id": "x", "page_index": 1}, fake_read_fail)
errors5 = validate(result5, {"material_id": "x", "page_index": 1})
print(f"  execution_status: {result5.get('execution_status')}")
print(f"  error_code: {result5.get('error_code')}")
ok5 = result5.get("execution_status") == "error" and len(result5.get("facts", [])) == 0
print(f"  error check: {'✅' if ok5 else '❌'}")

# 汇总
print(f"\n{'='*50}")
print("  阶段 3 验收汇总")
print(f"{'='*50}")
print(f"  测试 1 (合法闰日):  {'✅' if ok1 else '❌'}")
print(f"  测试 2 (非法日期):  {'✅' if ok2 else '❌'}")
print(f"  测试 3 (流水号短):  {'✅' if ok3 else '❌'}")
print(f"  测试 4 (遮挡):      {'✅' if ok4 else '❌'}")
print(f"  测试 5 (error):     {'✅' if ok5 else '❌'}")

all_ok = all([ok1, ok2, ok3, ok4, ok5])
print(f"\n  {'🎉 全部通过！' if all_ok else '⚠️ 有失败项，检查上面输出'}")