#!/usr/bin/env python3
"""payiing promotions.json 자동 점검 스크립트.

매일 KST 기준으로 실행되어 다음을 수행한다.
  1. promotions.json 을 읽어 구조 무결성(필수 필드)을 검증한다.
  2. startDate / endDate 가 없으면 period 문구에서 날짜를 파싱해 보완한다.
  3. 오늘(KST)이 종료일보다 지난 항목, 아직 시작 전인 항목의 state 를 다시 계산하고
     '오늘 추천'(isBestToday) 배지를 자동으로 내린다.
  4. summaryCount 를 실제 브랜드 수로 맞춘다.
  5. 프로모션 변동이 없더라도 updatedAt 을 현재 KST 시각으로 갱신해 저장한다.
     (방문자에게 '오늘 아침 새로 정리했다'는 사실이 보이도록 매일 시각을 새로 찍는다)

종료 코드 1 = 검증 실패. 워크플로가 실패로 표시되고 원인이 로그에 남는다.
"""
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "promotions.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
REQUIRED_BRAND_KEYS = ("id", "name", "highlight", "discountTag", "period")
DATE_RE = re.compile(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})")


def fail(msg):
    print(f"::error::{msg}", file=sys.stderr)
    sys.exit(1)


def today_kst():
    # 테스트용 기준일 고정: PAYIING_TODAY=2026-12-25
    override = os.environ.get("PAYIING_TODAY")
    if override:
        return datetime.date.fromisoformat(override)
    return datetime.datetime.now(KST).date()


def updated_label(now):
    ampm = "오전" if now.hour < 12 else "오후"
    hour12 = now.hour % 12 or 12
    return f"{now:%Y.%m.%d} {ampm} {hour12}:{now:%M} 업데이트"


def parse_iso(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def dates_from_period(period):
    """period 문구 안의 날짜 토큰을 찾아 (시작, 끝) 후보를 돌려준다."""
    found = []
    for y, m, d in DATE_RE.findall(period or ""):
        try:
            found.append(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            continue
    if not found:
        return None, None
    return min(found), max(found)


def main():
    if not os.path.exists(PATH):
        fail("promotions.json 파일이 없습니다.")

    try:
        with open(PATH, "r", encoding="utf-8") as f:
            original_text = f.read()
        data = json.loads(original_text)
    except json.JSONDecodeError as exc:
        fail(f"promotions.json 파싱 실패: {exc}")
    except OSError as exc:
        fail(f"promotions.json 읽기 실패: {exc}")

    pay_data = data.get("payData")
    if not isinstance(pay_data, dict) or not pay_data:
        fail("promotions.json 구조 오류: payData 객체가 없습니다.")

    today = today_kst()
    now = datetime.datetime.now(KST)
    changes = []

    for pay_key, pay in pay_data.items():
        brands = pay.get("brands")
        if not isinstance(brands, list) or not brands:
            fail(f"{pay_key}: brands 배열이 비어 있습니다.")
        missing = [k for k in ("id", "name") if not pay.get(k)]
        if missing:
            fail(f"{pay_key}: 결제수단 필수 필드 누락 {missing}")

        if pay.get("summaryCount") != len(brands):
            pay["summaryCount"] = len(brands)
            changes.append(f"{pay_key}: summaryCount={len(brands)} 로 보정")

        for brand in brands:
            for key in REQUIRED_BRAND_KEYS:
                if key not in brand:
                    fail(f"{pay_key}/{brand.get('id', '?')}: 필수 필드 누락 '{key}'")

            label = f"{pay_key}/{brand['id']}"
            state = brand.get("state") or "active"
            start = parse_iso(brand.get("startDate"))
            end = parse_iso(brand.get("endDate"))

            # 날짜 필드가 비어 있으면 period 문구에서 보완 (상시·행사없음 항목은 제외)
            if start is None and end is None and state != "none":
                p_start, p_end = dates_from_period(brand.get("period"))
                if p_end is not None:
                    start, end = p_start, p_end
                    brand["startDate"] = start.isoformat() if start else None
                    brand["endDate"] = end.isoformat()
                    changes.append(f"{label}: period에서 기간 보완({start}~{end})")

            if state == "none":
                new_state = "none"
            elif end is not None and today > end:
                new_state = "ended"
            elif start is not None and today < start:
                new_state = "upcoming"
            else:
                new_state = "active"

            if new_state != brand.get("state"):
                brand["state"] = new_state
                changes.append(f"{label}: state {state} -> {new_state}")

            if new_state != "active" and brand.get("isBestToday"):
                brand["isBestToday"] = False
                changes.append(f"{label}: 오늘 추천 배지 해제({new_state})")

    # 변동이 없어도 매일 아침 '오늘 날짜·시각'으로 갱신한다.
    data["updatedAt"] = updated_label(now)

    # 무결성: 직렬화 후 다시 읽어 구조가 유지되는지 확인
    try:
        new_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        json.loads(new_text)
    except (TypeError, ValueError) as exc:
        fail(f"promotions.json 직렬화 실패: {exc}")

    if new_text == original_text:
        # 같은 분에 다시 돌아 갱신 시각까지 같아진 경우에만 저장을 건너뛴다.
        print(f"변경 없음 (기준일 {today}, 항목 {sum(len(p['brands']) for p in pay_data.values())}건)")
        return

    try:
        with open(PATH, "w", encoding="utf-8") as f:
            f.write(new_text)
    except OSError as exc:
        fail(f"promotions.json 저장 실패: {exc}")

    print(f"promotions.json 갱신: {data.get('updatedAt')}")
    if changes:
        for line in changes:
            print(f"  - {line}")
    else:
        print("  - 프로모션 변동 없음 · 갱신 시각만 새로 기록")


if __name__ == "__main__":
    main()
