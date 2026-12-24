#!/usr/bin/env python3
"""payiing promotions.json 자동 점검 스크립트.

매일 KST 기준으로 실행되어 다음을 수행한다.
  1. promotions.json 을 읽어 구조 무결성(필수 필드)을 검증한다.
  2. startDate / endDate 가 없으면 period 문구에서 날짜를 파싱해 보완한다.
  3. 오늘(KST)이 종료일보다 지난 항목, 아직 시작 전인 항목의 state 를 다시 계산하고
     '오늘 추천'(isBestToday) 배지를 자동으로 내린다.
  4. 단기 스팟 혜택(spotEvents)의 날짜를 검증하고 state(active/upcoming/expired)를 다시 계산한다.
  5. 추가 혜택(extraBenefits — 통신사·카드사·제휴 멤버십·브랜드 앱)의 구조를 검증하고, 종료일이 지난 항목은
     목록에서 자동으로 정리(제거)한다. 상시 혜택은 날짜 없이 active 로 유지한다.
     '소진 시 종료'처럼 종료일이 정해지지 않은 행사는 startDate 만 두고 endDate 를 null 로 적으면
     시작 전에는 upcoming, 시작 후에는 active 로 두며 자동 정리하지 않는다.
  6. summaryCount 를 실제 브랜드 수로 맞춘다.
  7. 프로모션 변동이 없더라도 updatedAt 을 현재 KST 시각으로 갱신해 저장한다.
     (방문자에게 '오늘 아침 새로 정리했다'는 사실이 보이도록 매일 시각을 새로 찍는다)
     addedAt(신규 추가일, YYYY-MM-DD)은 지우지 않고 그대로 보존한다.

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
REQUIRED_SPOT_KEYS = (
    "id", "title", "brands", "payLabel", "payType",
    "discountText", "condition", "startDate", "endDate", "state",
)
SPOT_PAY_TYPES = ("kakao", "naver", "toss", "etc")
REQUIRED_EXTRA_KEYS = (
    "id", "provider", "providerType", "brands", "title", "benefitText",
    "period", "condition", "startDate", "endDate", "state",
)
EXTRA_PROVIDER_TYPES = ("telecom", "card", "membership", "brand")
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


def validate_added_at(label, value):
    """addedAt 은 선택 필드. 비어 있으면 통과, 있으면 YYYY-MM-DD 여야 한다.

    값은 지우거나 바꾸지 않고 그대로 보존한다(화면의 NEW 바·배지 기간 계산에 쓰임).
    """
    if value in (None, ""):
        return
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) or parse_iso(value) is None:
        fail(f"{label}: addedAt 은 YYYY-MM-DD 형식이어야 합니다 (값: {value!r}).")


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


def spot_state(start, end, today):
    """단기 스팟 혜택의 상태: 종료 지남 → expired, 시작 전 → upcoming, 그 외 → active."""
    if end < today:
        return "expired"
    if start > today:
        return "upcoming"
    return "active"


def validate_spot_events(data, today, changes):
    """spotEvents 를 검증하고 state 를 오늘 기준으로 다시 계산한다."""
    events = data.get("spotEvents")
    # spotEvents 는 빈 배열([])도 허용한다. 진행 중인 단기 혜택이 없을 때
    # 섹션을 숨기기 위해 0건으로 두는 것이 정상 상태이기 때문이다.
    if not isinstance(events, list):
        fail("promotions.json 구조 오류: spotEvents 배열이 없습니다.")

    seen_ids = set()
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            fail(f"spotEvents[{idx}]: 객체가 아닙니다.")
        missing = [k for k in REQUIRED_SPOT_KEYS if k not in ev]
        if missing:
            fail(f"spotEvents[{idx}]: 필수 필드 누락 {missing}")

        ev_id = ev.get("id")
        if not isinstance(ev_id, str) or not ev_id.strip():
            fail(f"spotEvents[{idx}]: id 가 비어 있습니다.")
        if ev_id in seen_ids:
            fail(f"spotEvents: id 중복 '{ev_id}'")
        seen_ids.add(ev_id)

        label = f"spot/{ev_id}"
        for key in ("title", "payLabel", "discountText", "condition"):
            if not isinstance(ev.get(key), str) or not ev.get(key).strip():
                fail(f"{label}: '{key}' 값이 비어 있습니다.")

        brands = ev.get("brands")
        if not isinstance(brands, list) or not brands:
            fail(f"{label}: brands 배열이 비어 있습니다.")
        if any(not isinstance(b, str) or not b.strip() for b in brands):
            fail(f"{label}: brands 항목은 비어 있지 않은 문자열이어야 합니다.")

        if ev.get("payType") not in SPOT_PAY_TYPES:
            fail(f"{label}: payType '{ev.get('payType')}' 은(는) {SPOT_PAY_TYPES} 중 하나여야 합니다.")

        start = parse_iso(ev.get("startDate"))
        end = parse_iso(ev.get("endDate"))
        if start is None or end is None:
            fail(f"{label}: startDate/endDate 가 YYYY-MM-DD 형식이 아닙니다.")
        if start > end:
            fail(f"{label}: startDate({start}) 가 endDate({end}) 보다 늦습니다.")

        validate_added_at(label, ev.get("addedAt"))

        new_state = spot_state(start, end, today)
        if ev.get("state") != new_state:
            old_state = ev.get("state")
            ev["state"] = new_state
            changes.append(f"{label}: state {old_state} -> {new_state}")

    return events


def validate_extra_benefits(data, today, changes):
    """extraBenefits(통신사·카드사·제휴 멤버십·브랜드 앱 추가 혜택)를 검증하고, 종료일이 지난 항목을 정리한다.

    - 상시 혜택은 startDate/endDate 를 null 로 두고 state 는 'active' 로 유지한다.
    - 종료일(endDate)이 오늘보다 이전이면 배열에서 제거한다(방문자에게 죽은 혜택을 보이지 않기 위함).
    """
    items = data.get("extraBenefits")
    # 빈 배열([])도 허용한다. 챙길 추가 혜택이 없을 때 섹션을 숨기는 것이 정상 상태다.
    if not isinstance(items, list):
        fail("promotions.json 구조 오류: extraBenefits 배열이 없습니다.")

    kept = []
    seen_ids = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            fail(f"extraBenefits[{idx}]: 객체가 아닙니다.")
        missing = [k for k in REQUIRED_EXTRA_KEYS if k not in item]
        if missing:
            fail(f"extraBenefits[{idx}]: 필수 필드 누락 {missing}")

        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            fail(f"extraBenefits[{idx}]: id 가 비어 있습니다.")
        if item_id in seen_ids:
            fail(f"extraBenefits: id 중복 '{item_id}'")
        seen_ids.add(item_id)

        label = f"extra/{item_id}"
        for key in ("provider", "title", "benefitText", "period", "condition"):
            if not isinstance(item.get(key), str) or not item.get(key).strip():
                fail(f"{label}: '{key}' 값이 비어 있습니다.")

        if item.get("providerType") not in EXTRA_PROVIDER_TYPES:
            fail(f"{label}: providerType '{item.get('providerType')}' 은(는) {EXTRA_PROVIDER_TYPES} 중 하나여야 합니다.")

        brands = item.get("brands")
        if not isinstance(brands, list) or not brands:
            fail(f"{label}: brands 배열이 비어 있습니다.")
        if any(not isinstance(b, str) or not b.strip() for b in brands):
            fail(f"{label}: brands 항목은 비어 있지 않은 문자열이어야 합니다.")

        start_raw = item.get("startDate")
        end_raw = item.get("endDate")
        start = parse_iso(start_raw)
        end = parse_iso(end_raw)
        if start_raw in (None, "") and end_raw in (None, ""):
            start = end = None  # 상시 혜택
        elif start is None:
            fail(f"{label}: startDate 는 YYYY-MM-DD 형식이어야 합니다 (날짜 없는 상시 혜택은 startDate·endDate 둘 다 null).")
        elif end_raw in (None, ""):
            end = None  # 소진 시 종료 등 종료일 미정 — startDate 이후 계속 active
        elif end is None:
            fail(f"{label}: endDate 는 null 이거나 YYYY-MM-DD 형식이어야 합니다.")
        elif start > end:
            fail(f"{label}: startDate({start}) 가 endDate({end}) 보다 늦습니다.")

        validate_added_at(label, item.get("addedAt"))

        # 종료일이 지난 추가 혜택은 목록에서 자동 정리한다.
        if end is not None and today > end:
            changes.append(f"{label}: 종료({end}) 지나 목록에서 제거")
            continue

        if start is not None and today < start:
            new_state = "upcoming"
        else:
            new_state = "active"
        if item.get("state") != new_state:
            old_state = item.get("state")
            item["state"] = new_state
            changes.append(f"{label}: state {old_state} -> {new_state}")

        kept.append(item)

    if len(kept) != len(items):
        data["extraBenefits"] = kept
    return kept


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

    spot_events = validate_spot_events(data, today, changes)
    extra_benefits = validate_extra_benefits(data, today, changes)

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
        print(f"변경 없음 (기준일 {today}, 브랜드 {sum(len(p['brands']) for p in pay_data.values())}건 · 스팟 {len(spot_events)}건 · 추가 혜택 {len(extra_benefits)}건)")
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
    active_spots = [e for e in spot_events if e.get("state") == "active"]
    print(f"  - 스팟 혜택 {len(spot_events)}건 (오늘 적용 {len(active_spots)}건)")
    active_extra = [e for e in extra_benefits if e.get("state") == "active"]
    print(f"  - 추가 혜택 {len(extra_benefits)}건 (오늘 적용 {len(active_extra)}건)")


if __name__ == "__main__":
    main()
