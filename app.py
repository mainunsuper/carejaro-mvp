import json
import time
import hashlib
import hmac
import base64
import io
import math
from datetime import datetime, date, timedelta, timezone
from typing import List

import altair as alt
import gspread
import pandas as pd
import streamlit as st
from google import genai
from google.genai import types
from google.oauth2.service_account import Credentials
from PIL import Image
from pydantic import BaseModel, Field

KST = timezone(timedelta(hours=9))


def now_kst() -> datetime:
    return datetime.now(KST).replace(tzinfo=None)


def safe_float(val, default: float = 0.0) -> float:
    try:
        f = float(str(val).strip())
        return default if math.isnan(f) or math.isinf(f) else f
    except (ValueError, TypeError):
        return default


# ==========================================
# 1. 페이지 및 프리미엄 헬스케어 UI 설정
# ==========================================
st.set_page_config(
    page_title="케어자로 (Carejaro) | GLP-1 스마트 케어",
    page_icon="💉",
    layout="centered",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
<style>
    @import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard/dist/web/static/pretendard.css');
    html, body, [class*="css"] {
        font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif;
    }
    header[data-testid="stHeader"] { background: transparent; }
    .stDeployButton { display: none; }

    .hero-banner {
        background: linear-gradient(135deg, #0F766E 0%, #0D9488 55%, #0284C7 100%);
        padding: 1.4rem 1.6rem;
        border-radius: 18px;
        color: #FFFFFF;
        box-shadow: 0 10px 25px -5px rgba(13, 148, 136, 0.25);
        margin-bottom: 1.15rem;
    }
    .hero-badge {
        display: inline-block;
        background: rgba(255, 255, 255, 0.18);
        padding: 0.2rem 0.65rem;
        border-radius: 999px;
        font-size: 0.74rem;
        font-weight: 700;
        letter-spacing: 0.04em;
        margin-bottom: 0.45rem;
    }
    .hero-title {
        font-size: 1.5rem;
        font-weight: 800;
        margin: 0;
        letter-spacing: -0.02em;
    }
    .hero-sub {
        font-size: 0.88rem;
        opacity: 0.92;
        margin-top: 0.3rem;
    }

    div[data-testid="stMetric"] {
        background-color: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-top: 3px solid #0D9488;
        padding: 0.85rem 0.95rem;
        border-radius: 14px;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    }
    div[data-testid="stMetric"] label {
        font-size: 0.78rem !important;
        color: #64748B !important;
        font-weight: 600 !important;
    }
    div[data-testid="stMetricValue"] {
        font-size: 1.3rem !important;
        font-weight: 800 !important;
        color: #0F172A !important;
    }

    button[data-baseweb="tab"] {
        font-weight: 700 !important;
        font-size: 0.92rem !important;
        padding: 0.55rem 0.9rem !important;
    }

    div.stButton > button[kind="primary"], div.stFormSubmitButton > button[kind="primary"] {
        background: linear-gradient(135deg, #0D9488 0%, #0F766E 100%);
        border: none;
        border-radius: 12px;
        font-weight: 700;
        padding: 0.55rem 1.15rem;
        box-shadow: 0 4px 12px rgba(13, 148, 136, 0.25);
    }

    div[data-testid="stExpander"] {
        background-color: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 14px;
        box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03);
    }
</style>
""",
    unsafe_allow_html=True,
)

# ==========================================
# 2. 상수 및 큐레이션 카탈로그 설정
# ==========================================
DAILY_MEAL_AI_LIMIT = 6      # 일반 사용자 하루 식단+인바디 AI 분석 상한
DAILY_REPORT_AI_LIMIT = 2    # 일반 사용자 하루 주간/월간 정밀 리포트 상한
ADMIN_USER_IDS = {"diet01", "admin", "admin01"}  # 테스트용 관리자 계정 (AI 호출 무제한)

MANAGEMENT_GOALS = [
    "체지방 집중 감량",
    "근손실 방어 & 단백질 목표 달성",
    "운동 병행 & 근력·수행 퍼포먼스 유지",
    "메스꺼움·속쓰림·역류 완화",
    "변비·더부룩함(위장관 부담) 관리",
    "수분 섭취 습관화 & 탈수 예방",
    "폭식·야식 차단 및 소식 습관 형성",
    "감량 정체기 돌파 & 반등 방지",
]

INJECTION_SITES = [
    "복부 좌측 (배꼽 왼쪽 5cm 이상)",
    "복부 우측 (배꼽 오른쪽 5cm 이상)",
    "허벅지 좌측 (앞·바깥쪽)",
    "허벅지 우측 (앞·바깥쪽)",
    "상완 좌측 (팔뚝 뒤·바깥쪽)",
    "상완 우측 (팔뚝 뒤·바깥쪽)",
]

CURATION_CATALOG = {
    "WPI_PROTEIN": {
        "badge": "근손실 방어 필수",
        "title": "유당 제거 순수 분리유청단백질(WPI) 쉐이크",
        "reason": "GLP-1 투약 중 급감하는 단백질 섭취를 속 부담 없이 1회 25g 이상 보충합니다.",
        "cta": "👉 분리유청단백질(WPI) 최저가 확인하기",
        "url": "https://www.coupang.com/np/search?q=WPI+분리유청단백질",
    },
    "FIBER_MAGNESIUM": {
        "badge": "위장관·변비 케어",
        "title": "차전자피 식이섬유 & 마그네슘 복합제",
        "reason": "위 배출 지연으로 인한 더부룩함과 변비 예방을 돕는 핵심 보조제입니다.",
        "cta": "👉 식이섬유·마그네슘 추천 제품 보기",
        "url": "https://www.coupang.com/np/search?q=차전자피+식이섬유+마그네슘",
    },
    "ELECTROLYTE": {
        "badge": "탈수·어지럼증 예방",
        "title": "무설탕 전해질 & 수분 보충 스틱",
        "reason": "식사량과 수분 섭취가 동시에 줄어들 때 생기는 기립성 어지럼증과 피로를 방지합니다.",
        "cta": "👉 무설탕 전해질 보충제 확인하기",
        "url": "https://www.coupang.com/np/search?q=무설탕+전해질+스틱",
    },
    "MEAL_KIT": {
        "badge": "소량 고영양 식단",
        "title": "고단백 저당 닭가슴살·도시락 패키지",
        "reason": "입맛이 없을 때도 적은 양으로 필수 단백질과 미량 영양소를 채울 수 있습니다.",
        "cta": "👉 고단백 저당 식단 구성 보기",
        "url": "https://www.coupang.com/np/search?q=고단백+저당+식단+도시락",
    },
}


# ==========================================
# 3. Pydantic 구조화 출력 스키마
# ==========================================
class UnifiedAnalysisResult(BaseModel):
    image_type: str = Field(description="'MEAL' (음식/영양제), 'INBODY' (체성분/체중계 결과지), 또는 'INVALID' (무관한 입력)")
    foods_detected: List[str] = Field(default_factory=list, description="인식된 음식 또는 영양제 목록")
    calories_kcal: float = Field(default=0.0, description="추정 총 칼로리 (kcal)")
    protein_g: float = Field(default=0.0, description="추정 단백질 (g)")
    carbs_g: float = Field(default=0.0, description="추정 탄수화물 (g)")
    fat_g: float = Field(default=0.0, description="추정 지방 (g)")
    gi_burden_level: str = Field(default="낮음", description="위장관 부담도: '낮음', '보통', '높음'")
    weight_kg: float = Field(default=0.0, description="체중 (kg)")
    skeletal_muscle_kg: float = Field(default=0.0, description="골격근량 (kg)")
    body_fat_mass_kg: float = Field(default=0.0, description="체지방량 (kg)")
    body_fat_pct: float = Field(default=0.0, description="체지방률 (%)")
    coaching_feedback: str = Field(description="마운자로 투약 주기 및 부작용을 고려한 맞춤 한국어 피드백 (2~3문장)")
    recommended_category: str = Field(default="WPI_PROTEIN", description="WPI_PROTEIN, FIBER_MAGNESIUM, ELECTROLYTE, MEAL_KIT 중 택1")


class PeriodReportResult(BaseModel):
    summary_headline: str = Field(description="기간 전체 핵심 요약 한 줄")
    muscle_fat_assessment: str = Field(description="체중 및 골격근/체지방 변화 평가")
    nutrition_hydration_review: str = Field(description="단백질·칼로리·수분 섭취 패턴 분석")
    side_effect_correlation: str = Field(description="투약 주기별 컨디션·부작용 연관성 분석")
    next_action_plan: List[str] = Field(description="다음 주 실행해야 할 구체적 액션 플랜 3가지")
    recommended_category: str = Field(default="WPI_PROTEIN", description="WPI_PROTEIN, FIBER_MAGNESIUM, ELECTROLYTE, MEAL_KIT 중 택1")


# ==========================================
# 4. API 클라이언트 & Google Sheets 유틸리티
# ==========================================
@st.cache_resource
def get_gemini_client():
    api_key = st.secrets.get("GEMINI_API_KEY", "")
    if not api_key:
        st.error("Secrets에 GEMINI_API_KEY가 설정되지 않았습니다.")
        st.stop()
    return genai.Client(api_key=api_key)


@st.cache_resource
def get_gspread_client():
    creds_dict = dict(st.secrets["gcp_service_account"])
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    return gspread.authorize(creds)


def find_secret_recursive(obj, keyword: str):
    if isinstance(obj, str) and keyword in obj:
        return obj.strip()
    if hasattr(obj, "items"):
        for _, v in obj.items():
            found = find_secret_recursive(v, keyword)
            if found:
                return found
    return None


@st.cache_resource
def get_worksheets():
    gc = get_gspread_client()
    sheet_url = find_secret_recursive(st.secrets, "docs.google.com/spreadsheets")
    if sheet_url:
        sh = gc.open_by_url(sheet_url)
    else:
        candidate = None
        for _, v in st.secrets.items():
            if isinstance(v, str) and not v.startswith("AIza") and not v.strip().startswith("{"):
                candidate = v.strip()
                break
        if candidate:
            sh = gc.open_by_key(candidate) if len(candidate) >= 35 and " " not in candidate else gc.open(candidate)
        else:
            files = gc.list_spreadsheet_files()
            if not files:
                raise RuntimeError("Secrets에 구글 시트 URL(SPREADSHEET_URL)을 등록해 주세요.")
            sh = gc.open_by_key(files[0]["id"])

    required_tabs = {
        "user_settings": ["user_id", "password_hash", "dose_mg", "last_dose_date", "injection_site", "height_cm", "focus_goals", "updated_at", "dose_count"],
        "dose_logs": ["timestamp", "user_id", "dose_mg", "dose_datetime", "injection_site", "week_label"],
        "meal_logs": ["timestamp", "user_id", "meal_type", "foods", "calories", "protein", "carbs", "fat", "gi_burden", "feedback", "week_label"],
        "inbody_logs": ["timestamp", "user_id", "weight_kg", "muscle_kg", "fat_kg", "fat_pct", "feedback", "week_label"],
        "water_logs": ["timestamp", "user_id", "amount_ml", "week_label"],
        "condition_logs": ["timestamp", "user_id", "date", "gi_symptoms", "energy_level", "memo", "week_label"],
    }

    result_ws = {}
    for title, headers in required_tabs.items():
        try:
            ws = sh.worksheet(title)
        except gspread.exceptions.WorksheetNotFound:
            try:
                ws = sh.add_worksheet(title=title, rows=1000, cols=len(headers))
                ws.append_row(headers)
            except gspread.exceptions.APIError:
                ws = sh.worksheet(title)
        result_ws[title] = ws
    return result_ws


@st.cache_data(ttl=60)
def safe_get_records(tab_name: str, uid: str = "") -> List[dict]:
    try:
        ws_map = get_worksheets()
        ws = ws_map[tab_name]
        rows = ws.get_all_values()
        if len(rows) <= 1:
            return []
        headers = [h.strip() for h in rows[0]]
        records = []
        for r in rows[1:]:
            padded = r + [""] * (len(headers) - len(r))
            rec = {headers[i]: padded[i] for i in range(len(headers))}
            if uid and str(rec.get("user_id") or list(rec.values())[0]).strip() != uid:
                continue

            # 시트 헤더명이 구버전/한글이어도 표준 키로 자동 보정
            if tab_name == "meal_logs":
                vals = list(rec.values())
                rec.setdefault("meal_type", rec.get("meal_slot") or rec.get("구분") or (vals[2] if len(vals) > 2 else ""))
                rec.setdefault("foods", rec.get("음식") or (vals[3] if len(vals) > 3 else ""))
                rec["calories"] = rec.get("calories") or rec.get("calories_kcal") or rec.get("kcal") or rec.get("칼로리") or (vals[4] if len(vals) > 4 else "0")
                rec["protein"] = rec.get("protein") or rec.get("protein_g") or rec.get("단백질") or (vals[5] if len(vals) > 5 else "0")
                rec["carbs"] = rec.get("carbs") or rec.get("carbs_g") or rec.get("탄수화물") or (vals[6] if len(vals) > 6 else "0")
                rec["fat"] = rec.get("fat") or rec.get("fat_g") or rec.get("지방") or (vals[7] if len(vals) > 7 else "0")
                rec.setdefault("gi_burden", rec.get("gi_burden_level") or rec.get("위장부담") or (vals[8] if len(vals) > 8 else ""))
            records.append(rec)
        return records
    except Exception:
        return []


def clear_all_caches():
    safe_get_records.clear()
    st.session_state.pop("cached_records", None)


def call_gemini_safe(client, contents, schema, temperature: float = 0.2):
    models_to_try = [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
    ]
    last_err = None
    for idx, model_name in enumerate(models_to_try):
        try:
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=temperature,
                    max_output_tokens=650,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
        except Exception as e:
            last_err = e
            err_msg = str(e)
            if any(code in err_msg for code in ["503", "UNAVAILABLE", "429", "500"]):
                time.sleep(0.5 * (idx + 1))
                continue
            raise e
    raise last_err


def hash_password(pw: str) -> str:
    return hashlib.sha256(pw.strip().encode("utf-8")).hexdigest()


SESSION_TTL_SECONDS = 43200  # 12시간 로그인 유지


def create_session_token(uid: str) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = f"{uid}:{exp}"
    secret = st.secrets.get("GEMINI_API_KEY", "carejaro_fallback_secret").encode("utf-8")
    sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    raw = f"{payload}:{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("utf-8")


def verify_session_token(token: str) -> str | None:
    try:
        decoded = base64.urlsafe_b64decode(token.encode("utf-8")).decode("utf-8")
        uid, exp_str, sig = decoded.split(":")
        if int(time.time()) > int(exp_str):
            return None
        payload = f"{uid}:{exp_str}"
        secret = st.secrets.get("GEMINI_API_KEY", "carejaro_fallback_secret").encode("utf-8")
        expected_sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
        if hmac.compare_digest(sig, expected_sig):
            return uid
    except Exception:
        return None
    return None


def get_week_label(dt_obj: date) -> str:
    first_day = dt_obj.replace(day=1)
    # 일요일(0) ~ 토요일(6) 기준 오프셋 변환 (한국 달력 기준)
    sun_offset = (first_day.weekday() + 1) % 7
    week_num = (dt_obj.day + sun_offset - 1) // 7 + 1
    return f"{dt_obj.strftime('%Y-%m')} {week_num}주차"


def estimate_tirzepatide_remaining(dose_mg: float, hours_elapsed: float) -> float:
    half_life_hours = 120.0
    if hours_elapsed <= 24:
        absorption_factor = 0.65 + 0.35 * (hours_elapsed / 24.0)
        return round(dose_mg * absorption_factor, 2)
    return round(dose_mg * (0.5 ** ((hours_elapsed - 24.0) / half_life_hours)), 2)


def get_next_site(current_site: str) -> str:
    if current_site in INJECTION_SITES:
        idx = INJECTION_SITES.index(current_site)
        return INJECTION_SITES[(idx + 1) % len(INJECTION_SITES)]
    return INJECTION_SITES[0]


def check_daily_ai_quota(uid: str, meals: List[dict], inbodies: List[dict]) -> tuple[bool, int]:
    if str(uid).strip().lower() in ADMIN_USER_IDS:
        return True, 999
    today_prefix = now_kst().strftime("%Y-%m-%d")
    meal_cnt = sum(1 for r in meals if str(r.get("timestamp", "")).startswith(today_prefix))
    ib_cnt = sum(1 for r in inbodies if str(r.get("timestamp", "")).startswith(today_prefix))
    used = meal_cnt + ib_cnt
    return (used < DAILY_MEAL_AI_LIMIT), max(0, DAILY_MEAL_AI_LIMIT - used)


def render_curation_card(cat_key: str):
    item = CURATION_CATALOG.get(cat_key, CURATION_CATALOG["WPI_PROTEIN"])
    st.markdown(
        f"""
        <div style="background:#F0FDFA; border:1px solid #99F6E4; border-left:4px solid #0D9488;
                    border-radius:12px; padding:1rem 1.15rem; margin-top:0.8rem;">
            <div style="font-size:0.75rem; font-weight:700; color:#0F766E; margin-bottom:0.2rem;">
                💡 맞춤 케어 큐레이션 · {item['badge']}
            </div>
            <div style="font-size:1.02rem; font-weight:800; color:#0F172A; margin-bottom:0.25rem;">
                {item['title']}
            </div>
            <div style="font-size:0.86rem; color:#334155; margin-bottom:0.65rem;">
                {item['reason']}
            </div>
            <a href="{item['url']}" target="_blank"
               style="display:inline-block; background:#0D9488; color:#FFFFFF; text-decoration:none;
                      font-size:0.84rem; font-weight:700; padding:0.45rem 0.9rem; border-radius:8px;">
                {item['cta']}
            </a>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_footer_disclaimer():
    st.divider()
    st.markdown(
        """
<div style="background-color:#F8FAFC; border:1px solid #E2E8F0; border-radius:12px;
            padding:0.95rem 1.1rem; font-size:0.78rem; color:#64748B; line-height:1.55;">
    ⚠️ <strong>의료 및 건강 관리 유의사항</strong><br>
    • 본 서비스(케어자로)에서 제공하는 체내 약물 잔존량 추정치, 영양 분석 및 AI 코칭은 일반적인 약동학(반감기) 모델과 입력 데이터를 기반으로 한 <strong>자기관리 참고용 정보</strong>이며, 의사의 전문적인 의학적 진단·처방·투약 지시를 대체하지 않습니다.<br>
    • 심한 구토, 지속적인 복통, 탈수, 저혈당 의심 증상 등 이상 반응이 나타날 경우 즉시 투약을 중단하고 담당 전문의와 상담하시기 바랍니다.<br>
    • 추천 제품 링크를 통한 구매 시 서비스 운영자에게 소정의 제휴 수수료가 지급될 수 있으나, 구매자에게 추가 비용은 발생하지 않습니다.
</div>
""",
        unsafe_allow_html=True,
    )


# ==========================================
# 5. 히어로 헤더 & 로그인 / 회원가입 게이트
# ==========================================
st.markdown(
    """
<div class="hero-banner">
    <div class="hero-badge">GLP-1 SMART CARE COACH</div>
    <div class="hero-title">💉 케어자로 (Carejaro)</div>
    <div class="hero-sub">투약 주기별 약물 잔존량 · 근손실 방어 식단 · 인바디 통합 모니터링</div>
</div>
""",
    unsafe_allow_html=True,
)

ws_map = get_worksheets()
client = get_gemini_client()

if "logged_in_user" not in st.session_state:
    st.session_state.logged_in_user = None

if not st.session_state.logged_in_user:
    saved_token = st.query_params.get("session", "")
    if saved_token:
        restored_uid = verify_session_token(saved_token)
        if restored_uid:
            st.session_state.logged_in_user = restored_uid
            st.rerun()
        else:
            st.query_params.clear()

if not st.session_state.logged_in_user:
    tab_login, tab_register = st.tabs(["🔑 로그인", "🆕 신규 사용자 등록"])

    with tab_login:
        with st.form("login_form"):
            in_uid = st.text_input("닉네임 코드 (예: diet01)", placeholder="등록하신 영문/숫자 코드")
            in_pw = st.text_input("비밀번호 (8자리 이상)", type="password")
            submitted = st.form_submit_button("접속하기", type="primary", use_container_width=True)
            if submitted:
                uid_clean = in_uid.strip()
                input_clean = in_pw.strip()
                if not uid_clean or not input_clean:
                    st.warning("닉네임 코드와 비밀번호를 모두 입력해 주세요.")
                else:
                    clear_all_caches()
                    users = safe_get_records("user_settings")
                    matched = next(
                        (
                            u for u in users
                            if str(u.get("user_id") or u.get("nickname") or list(u.values())[0]).strip() == uid_clean
                        ),
                        None,
                    )
                    if not matched:
                        st.error("등록되지 않은 닉네임 코드입니다. 신규 등록 탭에서 먼저 등록해 주세요.")
                    else:
                        vals = list(matched.values())
                        stored_pw = str(
                            matched.get("password_hash")
                            or matched.get("password")
                            or matched.get("pw")
                            or matched.get("비밀번호")
                            or (vals[1] if len(vals) > 1 else "")
                        ).strip()

                        is_valid = (
                            stored_pw == hash_password(input_clean)
                            or stored_pw == input_clean
                            or stored_pw == hashlib.sha256(f"carejaro_{input_clean}".encode()).hexdigest()
                        )
                        if not is_valid:
                            st.error("비밀번호가 일치하지 않습니다.")
                        else:
                            st.query_params["session"] = create_session_token(uid_clean)
                            st.session_state.logged_in_user = uid_clean
                            st.rerun()

    with tab_register:
        with st.form("register_form"):
            new_uid = st.text_input("사용할 닉네임 코드", placeholder="실명 대신 영문+숫자 조합 권장")
            new_pw = st.text_input("비밀번호 설정 (8자리 이상)", type="password")
            new_pw2 = st.text_input("비밀번호 확인", type="password")
            c1, c2 = st.columns(2)
            with c1:
                init_dose = st.selectbox("현재 투약 용량 (mg)", [2.5, 5.0, 7.5, 10.0, 12.5, 15.0], index=0)
                init_dose_count = st.number_input("현재까지 맞은 누적 회차 (회)", min_value=1, max_value=200, value=1, step=1)
                init_height = st.number_input("신장 (cm)", min_value=130.0, max_value=210.0, value=170.0, step=0.5)
            with c2:
                init_date = st.date_input("최근 투약일", value=now_kst().date())
                init_site = st.selectbox("최근 주사 부위", INJECTION_SITES, index=0)
            init_goals = st.multiselect(
                "중점 관리 목표 (복수 선택 가능)",
                MANAGEMENT_GOALS,
                default=["체지방 집중 감량", "근손실 방어 & 단백질 목표 달성", "수분 섭취 습관화 & 탈수 예방"],
            )
            reg_btn = st.form_submit_button("등록 완료 및 시작하기", type="primary", use_container_width=True)
            if reg_btn:
                uid_clean = new_uid.strip()
                if len(uid_clean) < 3:
                    st.error("닉네임 코드는 3자 이상 입력해 주세요.")
                elif len(new_pw) < 8:
                    st.error("비밀번호는 8자리 이상으로 설정해 주세요.")
                elif new_pw != new_pw2:
                    st.error("비밀번호 확인이 일치하지 않습니다.")
                else:
                    users = safe_get_records("user_settings")
                    if any(str(u.get("user_id") or list(u.values())[0]).strip() == uid_clean for u in users):
                        st.error("이미 사용 중인 닉네임 코드입니다.")
                    else:
                        now_str = now_kst().strftime("%Y-%m-%d %H:%M:%S")
                        dose_dt_init = f"{init_date.strftime('%Y-%m-%d')} 09:00"
                        ws_map["user_settings"].append_row([
                            uid_clean,
                            hash_password(new_pw),
                            str(init_dose),
                            dose_dt_init,
                            init_site,
                            str(init_height),
                            ", ".join(init_goals),
                            now_str,
                            str(init_dose_count),
                        ])
                        clear_all_caches()
                        st.query_params["session"] = create_session_token(uid_clean)
                        st.session_state.logged_in_user = uid_clean
                        st.rerun()

    render_footer_disclaimer()
    st.stop()


# ==========================================
# 6. 로그인 사용자 데이터 로드 (세션 메모리 캐싱으로 0.2초 전환)
# ==========================================
user_id = st.session_state.logged_in_user
is_admin_user = str(user_id).strip().lower() in ADMIN_USER_IDS

if "cached_records" not in st.session_state or st.session_state.get("cached_uid") != user_id:
    all_settings = safe_get_records("user_settings")
    u_cfg = next(
        (u for u in all_settings if str(u.get("user_id") or list(u.values())[0]).strip() == user_id),
        None,
    )
    st.session_state["cached_uid"] = user_id
    st.session_state["cached_records"] = {
        "user_cfg": u_cfg,
        "dose": safe_get_records("dose_logs", user_id),
        "meal": safe_get_records("meal_logs", user_id),
        "inbody": safe_get_records("inbody_logs", user_id),
        "water": safe_get_records("water_logs", user_id),
        "cond": safe_get_records("condition_logs", user_id),
    }

user_cfg = st.session_state["cached_records"]["user_cfg"]
if not user_cfg:
    clear_all_caches()
    st.session_state.logged_in_user = None
    st.rerun()

dose_records = st.session_state["cached_records"]["dose"]
meal_records = st.session_state["cached_records"]["meal"]
ib_records = st.session_state["cached_records"]["inbody"]
water_records = st.session_state["cached_records"]["water"]
cond_records = st.session_state["cached_records"]["cond"]

current_dose_mg = safe_float(user_cfg.get("dose_mg"), 2.5)
current_height_cm = safe_float(user_cfg.get("height_cm"), 170.0)
saved_last_dose_str = str(user_cfg.get("last_dose_date") or now_kst().strftime("%Y-%m-%d 09:00"))
last_site = str(user_cfg.get("injection_site") or INJECTION_SITES[0])
saved_goals_raw = [g.strip() for g in str(user_cfg.get("focus_goals") or "").split(",") if g.strip()]
saved_goals_valid = [g for g in saved_goals_raw if g in MANAGEMENT_GOALS]

last_dose_dt = pd.to_datetime(saved_last_dose_str, errors="coerce")
if pd.isna(last_dose_dt):
    last_dose_dt = pd.Timestamp(now_kst())

hours_elapsed = max(0.0, (now_kst() - last_dose_dt.to_pydatetime()).total_seconds() / 3600.0)
days_elapsed = int(hours_elapsed // 24) + 1
remaining_mg = estimate_tirzepatide_remaining(current_dose_mg, hours_elapsed)

raw_dc = user_cfg.get("dose_count")
if raw_dc in (None, "") and len(user_cfg) > 8:
    raw_dc = list(user_cfg.values())[8]
try:
    base_dose_count = max(0, int(float(str(raw_dc).strip())))
except (ValueError, TypeError):
    base_dose_count = 1 if not dose_records else 0

total_doses_count = max(1, base_dose_count + len(dose_records))
current_week_label = get_week_label(now_kst().date())

# 가장 최근 인바디 체중 추출
latest_weight = 75.0
if ib_records:
    last_ib = ib_records[-1]
    for w_key in ["weight_kg", "weight", "체중", "체중(kg)"]:
        w_val = safe_float(last_ib.get(w_key), 0.0)
        if w_val > 0:
            latest_weight = w_val
            break

goals_joined = " ".join(saved_goals_valid)
protein_factor = 1.6 if any(k in goals_joined for k in ["근손실", "운동", "근육"]) else 1.2
target_protein_g = round(latest_weight * protein_factor, 1)
target_water_ml = round(latest_weight * 32 / 100) * 100

with st.sidebar:
    st.markdown(f"### 👤 `{user_id}` 님" + (" 🛠️" if is_admin_user else ""))
    st.caption(f"현재 용량: **{current_dose_mg}mg** · 누적 **{total_doses_count}회차** · 권장 단백질 **{target_protein_g}g**")
    if saved_goals_valid:
        st.caption("🎯 목표: " + ", ".join(saved_goals_valid[:3]) + (" 외" if len(saved_goals_valid) > 3 else ""))

    if st.button("🔄 구글 시트 최신 동기화", use_container_width=True):
        clear_all_caches()
        st.rerun()

    if st.button("🚪 로그아웃", use_container_width=True):
        st.query_params.clear()
        clear_all_caches()
        st.session_state.logged_in_user = None
        st.rerun()

    st.divider()

    with st.expander("⚙️ 내 기본 정보 및 목표 수정", expanded=False):
        with st.form("edit_profile_form"):
            dose_opts = [2.5, 5.0, 7.5, 10.0, 12.5, 15.0]
            p_dose_idx = dose_opts.index(current_dose_mg) if current_dose_mg in dose_opts else 0
            edit_dose = st.selectbox("투약 용량 (mg)", dose_opts, index=p_dose_idx)
            edit_dose_count = st.number_input("현재 누적 회차 (회)", min_value=1, max_value=200, value=int(total_doses_count), step=1)
            edit_height = st.number_input("신장 (cm)", min_value=130.0, max_value=210.0, value=current_height_cm, step=0.5)
            edit_date = st.date_input("최근 투약일", value=last_dose_dt.date())
            p_site_idx = INJECTION_SITES.index(last_site) if last_site in INJECTION_SITES else 0
            edit_site = st.selectbox("최근 주사 부위", INJECTION_SITES, index=p_site_idx)
            edit_goals = st.multiselect(
                "중점 관리 목표",
                MANAGEMENT_GOALS,
                default=saved_goals_valid if saved_goals_valid else ["체지방 집중 감량", "근손실 방어 & 단백질 목표 달성"],
            )
            save_profile_btn = st.form_submit_button("정보 수정 저장", type="primary", use_container_width=True)
            if save_profile_btn:
                now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")
                orig_time = saved_last_dose_str.split(" ")[1] if " " in saved_last_dose_str else "09:00"
                new_dose_dt_str = f"{edit_date.strftime('%Y-%m-%d')} {orig_time}"
                all_rows = ws_map["user_settings"].get_all_values()
                if len(all_rows) > 1:
                    h = all_rows[0]
                    u_idx = (h.index("user_id") + 1) if "user_id" in h else 1
                    for r_idx, row in enumerate(all_rows[1:], start=2):
                        if len(row) >= u_idx and row[u_idx - 1].strip() == user_id:
                            if "dose_mg" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("dose_mg") + 1, str(edit_dose))
                            if "last_dose_date" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("last_dose_date") + 1, new_dose_dt_str)
                            if "injection_site" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("injection_site") + 1, edit_site)
                            if "height_cm" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("height_cm") + 1, str(edit_height))
                            if "focus_goals" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("focus_goals") + 1, ", ".join(edit_goals))
                            if "updated_at" in h:
                                ws_map["user_settings"].update_cell(r_idx, h.index("updated_at") + 1, now_ts)
                            col_dc = (h.index("dose_count") + 1) if "dose_count" in h else 9
                            adjusted_base = max(0, int(edit_dose_count) - len(dose_records))
                            ws_map["user_settings"].update_cell(r_idx, col_dc, str(adjusted_base))
                            break
                clear_all_caches()
                st.success("프로필 정보가 수정되었습니다!")
                st.rerun()

    if is_admin_user:
        st.divider()
        with st.expander("🛠️ 관리자 패널 · 사용자 계정 관리", expanded=True):
            all_u_list = safe_get_records("user_settings")
            target_uids = [
                str(u.get("user_id") or list(u.values())[0]).strip()
                for u in all_u_list
                if str(u.get("user_id") or list(u.values())[0]).strip().lower() not in (ADMIN_USER_IDS | {""})
            ]
            st.caption(f"현재 등록된 일반 사용자: **{len(target_uids)}명**")
            if target_uids:
                del_target_uid = st.selectbox(
                    "삭제할 사용자 코드 선택",
                    target_uids,
                    key="admin_del_target_uid",
                )
                confirm_admin_del = st.checkbox(
                    f"'{del_target_uid}' 계정 및 모든 기록 영구 삭제 확인",
                    key="admin_del_confirm_chk",
                )
                if st.button(
                    "🗑️ 선택한 계정 일괄 삭제",
                    key="btn_admin_delete_user",
                    type="primary",
                    use_container_width=True,
                ):
                    if not confirm_admin_del:
                        st.warning("위 영구 삭제 확인 체크박스를 먼저 선택해 주세요.")
                    else:
                        for _, ws in ws_map.items():
                            rows = ws.get_all_values()
                            if len(rows) > 1:
                                h = rows[0]
                                u_col = h.index("user_id") if "user_id" in h else 0
                                for idx in range(len(rows) - 1, 0, -1):
                                    if len(rows[idx]) > u_col and rows[idx][u_col].strip() == del_target_uid:
                                        ws.delete_rows(idx + 1)
                        clear_all_caches()
                        st.success(f"'{del_target_uid}' 계정의 모든 데이터가 삭제되었습니다.")
                        st.rerun()
            else:
                st.info("삭제 가능한 일반 사용자 계정이 없습니다.")

    st.divider()
    with st.expander("⚠️ 회원 탈퇴 및 기록 삭제"):
        st.caption("탈퇴 시 모든 기록이 삭제되며 복구할 수 없습니다.")
        del_pw = st.text_input("비밀번호 확인", type="password", key="del_pw_input")
        if st.button("영구 탈퇴 실행", type="secondary", use_container_width=True):
            vals = list(user_cfg.values())
            stored_pw = str(user_cfg.get("password_hash") or (vals[1] if len(vals) > 1 else "")).strip()
            if stored_pw in (hash_password(del_pw), del_pw.strip()):
                for _, ws in ws_map.items():
                    rows = ws.get_all_values()
                    if len(rows) > 1:
                        h = rows[0]
                        u_col = h.index("user_id") if "user_id" in h else 0
                        for idx in range(len(rows) - 1, 0, -1):
                            if len(rows[idx]) > u_col and rows[idx][u_col] == user_id:
                                ws.delete_rows(idx + 1)
                clear_all_caches()
                st.session_state.logged_in_user = None
                st.success("모든 데이터가 삭제되었습니다.")
                st.rerun()
            else:
                st.error("비밀번호가 올바르지 않습니다.")


# ==========================================
# 7. 메인 3개 탭 구성
# ==========================================
tab_today, tab_weekly, tab_monthly = st.tabs([
    "📸 오늘 기록 & 분석",
    "📅 주별 상세 기록",
    "📆 월간 전체 모니터링",
])

# ------------------------------------------
# TAB 1: 오늘 기록 & 분석
# ------------------------------------------
with tab_today:
    st.subheader(f"📊 투약 {days_elapsed}일 차 ({current_dose_mg}mg · {total_doses_count}회차)")
    st.caption(f"현재 추정 체내 약물 잔존량: **{remaining_mg}mg** | 기준 주차: {current_week_label}")

    if days_elapsed <= 3:
        st.info(
            "**1~3일 차 (약효 최고조 · 위장관 집중 관리기)**\n\n"
            "혈중 농도가 가장 높아 포만감이 강하고 메스꺼움·속쓰림이 생기기 쉽습니다. 기름진 음식을 피하고 소량씩 단백질과 수분을 나눠 섭취하세요."
        )
    elif days_elapsed <= 5:
        st.success(
            "**4~5일 차 (안정적 감량 · 근손실 방어 최적기)**\n\n"
            "위장 부담이 한결 가벼워지는 시기입니다. 목표 단백질과 가벼운 근력 운동을 병행해 체지방 위주 감량을 유도하세요."
        )
    else:
        st.warning(
            "**6~7일 차 (약효 감쇠 · 가짜 식욕 반등기)**\n\n"
            "혈중 농도가 떨어지며 식욕이 올라올 수 있습니다. 정제 탄수화물 대신 수분·식이섬유·단백질로 포만감을 먼저 채우세요."
        )

    curve_hours = list(range(0, 169, 6))
    curve_df = pd.DataFrame({
        "경과일": [round(h / 24.0, 2) for h in curve_hours],
        "예상잔존량(mg)": [estimate_tirzepatide_remaining(current_dose_mg, float(h)) for h in curve_hours],
    })
    now_day_x = min(7.0, round(hours_elapsed / 24.0, 2))
    now_point_df = pd.DataFrame({"경과일": [now_day_x], "예상잔존량(mg)": [remaining_mg]})

    area_chart = (
        alt.Chart(curve_df)
        .mark_area(
            line={"color": "#0D9488", "width": 2.5},
            color=alt.Gradient(
                gradient="linear",
                stops=[
                    alt.GradientStop(color="rgba(13, 148, 136, 0.35)", offset=0),
                    alt.GradientStop(color="rgba(13, 148, 136, 0.02)", offset=1),
                ],
                x1=1, x2=1, y1=1, y2=0,
            ),
        )
        .encode(
            x=alt.X("경과일:Q", title="투약 후 경과일 (0~7일)", scale=alt.Scale(domain=[0, 7])),
            y=alt.Y("예상잔존량(mg):Q", title="잔존량 (mg)"),
            tooltip=["경과일", "예상잔존량(mg)"],
        )
    )
    point_chart = (
        alt.Chart(now_point_df)
        .mark_circle(color="#E11D48", size=110)
        .encode(x="경과일:Q", y="예상잔존량(mg):Q", tooltip=["경과일", "예상잔존량(mg)"])
    )
    st.altair_chart((area_chart + point_chart).properties(height=155), use_container_width=True)

    with st.expander("💉 오늘 주사 맞음 · 용량·시간·부위 기록하기", expanded=False):
        rec_next_site = get_next_site(last_site)
        st.caption(f"📌 직전 투여: {saved_last_dose_str} · {last_site} ({current_dose_mg}mg) → **권장 로테이션: {rec_next_site}**")
        dc1, dc2 = st.columns(2)
        with dc1:
            dose_opts = [2.5, 5.0, 7.5, 10.0, 12.5, 15.0]
            def_idx = dose_opts.index(current_dose_mg) if current_dose_mg in dose_opts else 0
            new_dose_mg = st.selectbox("투약 용량 (mg) · 증량/감량 선택", dose_opts, index=def_idx)
            new_dose_date = st.date_input("투약 날짜", value=now_kst().date())
        with dc2:
            new_dose_time = st.time_input("투약 시간", value=now_kst().time())
            site_idx = INJECTION_SITES.index(rec_next_site) if rec_next_site in INJECTION_SITES else 0
            new_site = st.selectbox("주사 부위", INJECTION_SITES, index=site_idx)

        if st.button("💉 주사 기록 저장", key="btn_save_dose", type="primary", use_container_width=True):
            dose_dt_str = f"{new_dose_date.strftime('%Y-%m-%d')} {new_dose_time.strftime('%H:%M')}"
            now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")
            ws_map["dose_logs"].append_row([
                now_ts, user_id, str(new_dose_mg), dose_dt_str, new_site, current_week_label
            ])
            all_rows = ws_map["user_settings"].get_all_values()
            if len(all_rows) > 1:
                h = all_rows[0]
                u_idx = (h.index("user_id") + 1) if "user_id" in h else 1
                for r_idx, row in enumerate(all_rows[1:], start=2):
                    if len(row) >= u_idx and row[u_idx - 1].strip() == user_id:
                        if "dose_mg" in h:
                            ws_map["user_settings"].update_cell(r_idx, h.index("dose_mg") + 1, str(new_dose_mg))
                        if "last_dose_date" in h:
                            ws_map["user_settings"].update_cell(r_idx, h.index("last_dose_date") + 1, dose_dt_str)
                        if "injection_site" in h:
                            ws_map["user_settings"].update_cell(r_idx, h.index("injection_site") + 1, new_site)
                        if "updated_at" in h:
                            ws_map["user_settings"].update_cell(r_idx, h.index("updated_at") + 1, now_ts)
                        break
            st.session_state["cached_records"]["dose"].append({
                "timestamp": now_ts,
                "user_id": user_id,
                "dose_mg": str(new_dose_mg),
                "dose_datetime": dose_dt_str,
                "injection_site": new_site,
                "week_label": current_week_label,
            })
            st.session_state["cached_records"]["user_cfg"]["dose_mg"] = str(new_dose_mg)
            st.session_state["cached_records"]["user_cfg"]["last_dose_date"] = dose_dt_str
            st.session_state["cached_records"]["user_cfg"]["injection_site"] = new_site
            st.success("✅ 투약 기록이 저장되었으며 상단 주기가 최신화되었습니다!")
            st.rerun()

    today_str = now_kst().date().strftime("%Y-%m-%d")
    today_meals = [r for r in meal_records if str(r.get("timestamp", "")).startswith(today_str)]
    today_waters = [r for r in water_records if str(r.get("timestamp", "")).startswith(today_str)]

    sum_kcal = sum(
        safe_float(r.get("calories") or r.get("calories_kcal") or r.get("kcal"))
        for r in today_meals
    )
    sum_prot = sum(
        safe_float(r.get("protein") or r.get("protein_g"))
        for r in today_meals
    )
    sum_carb = sum(
        safe_float(r.get("carbs") or r.get("carbs_g"))
        for r in today_meals
    )
    sum_fat = sum(
        safe_float(r.get("fat") or r.get("fat_g"))
        for r in today_meals
    )
    sum_water = sum(int(safe_float(r.get("amount_ml"), 0.0)) for r in today_waters)

    m1, m2, m3 = st.columns(3)
    m1.metric("오늘 섭취 열량", f"{int(sum_kcal):,} kcal")
    m2.metric("오늘 단백질", f"{round(sum_prot, 1)} / {target_protein_g} g")
    m3.metric("오늘 수분", f"{sum_water:,} / {target_water_ml:,} ml")
    st.caption(
        f"🥗 오늘 탄단지 누적: **탄수화물 {round(sum_carb, 1)}g** · **단백질 {round(sum_prot, 1)}g** · **지방 {round(sum_fat, 1)}g**"
    )

    st.markdown("##### 💧 원클릭 수분 기록")
    wc1, wc2, wc3 = st.columns(3)
    for col, ml_val in zip([wc1, wc2, wc3], [250, 500, 1000]):
        if col.button(f"+{ml_val}ml 추가", key=f"water_{ml_val}", use_container_width=True):
            now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")
            ws_map["water_logs"].append_row([
                now_ts,
                user_id,
                str(ml_val),
                current_week_label,
            ])
            st.session_state["cached_records"]["water"].append({
                "timestamp": now_ts,
                "user_id": user_id,
                "amount_ml": str(ml_val),
                "week_label": current_week_label,
            })
            st.rerun()

    st.divider()

    can_ai, remain_ai = check_daily_ai_quota(user_id, meal_records, ib_records)
    quota_badge = "무제한 (관리자)" if is_admin_user else f"오늘 잔여 {remain_ai}/{DAILY_MEAL_AI_LIMIT}회"
    st.markdown(f"##### 📸 한 컷 통합 AI 분석 (식단 · 영양제 · 인바디) `{quota_badge}`")
    meal_slot = st.selectbox("기록 구분 (식단 사진일 때 적용)", ["아침", "점심", "저녁", "간식·보충제"], key="photo_meal_slot")
    portion_ratio = st.slider("실제 섭취량 비율 (남겼을 때 조절)", min_value=10, max_value=150, value=100, step=10, format="%d%%")

    uploaded_file = st.file_uploader("음식 사진, 영양제 라벨 또는 인바디/체중계 화면 업로드", type=["jpg", "jpeg", "png", "webp"])
    if uploaded_file is not None:
        img = Image.open(uploaded_file).convert("RGB")
        st.image(img, caption="업로드된 이미지", use_container_width=True)
        if st.button("🔍 AI 자동 판별 · 분석 및 기록 저장", key="btn_photo_ai", type="primary", use_container_width=True):
            if not can_ai:
                st.error(f"일일 AI 분석 한도({DAILY_MEAL_AI_LIMIT}회)를 모두 사용하셨습니다. 내일 다시 이용해 주세요.")
            else:
                with st.spinner("이미지를 분석하고 기록을 저장 중입니다..."):
                    ai_img = img.copy()
                    ai_img.thumbnail((768, 768))
                    buf = io.BytesIO()
                    ai_img.save(buf, format="JPEG", quality=80)
                    img_part = types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg")

                    img_prompt = f"""
                    당신은 GLP-1 비만치료제(마운자로 {current_dose_mg}mg, 투약 {days_elapsed}일 차) 투약자를 전담하는 영양·체성분 AI 코치입니다.
                    사용자 중점 관리 목표: {', '.join(saved_goals_valid)}
                    [엄격한 주제 제한 규칙]
                    - 오직 음식, 음료, 영양제, 식단 또는 인바디/체중계 결과 화면만 분석하세요.
                    - 무관한 문서, 풍경, 사물 등이라면 `image_type`을 `'INVALID'`로 반환하고 수치는 모두 `0`, `coaching_feedback`에는 `"케어자로는 식단, 영양제 및 인바디 결과지만 분석할 수 있습니다."`라고 반환하세요.

                    [분석 지침]
                    1. 음식/영양제 사진이면 `image_type`을 `'MEAL'`로 설정하고, 1인분 전체 기준 영양소를 추정한 뒤 위장관 부담도(`낮음`/`보통`/`높음`)와 투약 {days_elapsed}일 차 맞춤 코칭을 작성하세요.
                    2. 인바디/체성분 결과지 화면이면 `image_type`을 `'INBODY'`로 설정하고 체중(kg), 골격근량(kg), 체지방량(kg), 체지방률(%)을 정확히 추출한 뒤 근손실 여부를 평가하세요.
                    """
                    try:
                        resp = call_gemini_safe(client, [img_part, img_prompt], UnifiedAnalysisResult, temperature=0.2)
                        res = UnifiedAnalysisResult.model_validate_json(resp.text)
                        now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")

                        if res.image_type == "INVALID":
                            st.warning(res.coaching_feedback)
                        elif res.image_type == "INBODY":
                            fat_kg_val = res.body_fat_mass_kg
                            if fat_kg_val <= 0 and res.weight_kg > 0 and res.body_fat_pct > 0:
                                fat_kg_val = round(res.weight_kg * (res.body_fat_pct / 100.0), 2)
                            elif res.body_fat_pct <= 0 and res.weight_kg > 0 and fat_kg_val > 0:
                                res.body_fat_pct = round((fat_kg_val / res.weight_kg) * 100.0, 2)

                            ws_map["inbody_logs"].append_row([
                                now_ts,
                                user_id,
                                str(round(res.weight_kg, 2)),
                                str(round(res.skeletal_muscle_kg, 2)),
                                str(round(fat_kg_val, 2)),
                                str(round(res.body_fat_pct, 2)),
                                res.coaching_feedback,
                                current_week_label,
                            ])
                            st.session_state["cached_records"]["inbody"].append({
                                "timestamp": now_ts,
                                "user_id": user_id,
                                "weight_kg": round(res.weight_kg, 2),
                                "muscle_kg": round(res.skeletal_muscle_kg, 2),
                                "skeletal_muscle_kg": round(res.skeletal_muscle_kg, 2),
                                "fat_kg": round(fat_kg_val, 2),
                                "body_fat_mass_kg": round(fat_kg_val, 2),
                                "fat_pct": round(res.body_fat_pct, 2),
                                "body_fat_pct": round(res.body_fat_pct, 2),
                                "feedback": res.coaching_feedback,
                                "week_label": current_week_label,
                            })
                            st.session_state["last_ai_result"] = {
                                "type": "INBODY",
                                "data": res.model_dump(),
                            }
                            st.rerun()
                        else:
                            ratio = portion_ratio / 100.0
                            adj_kcal = round(res.calories_kcal * ratio, 1)
                            adj_prot = round(res.protein_g * ratio, 1)
                            adj_carb = round(res.carbs_g * ratio, 1)
                            adj_fat = round(res.fat_g * ratio, 1)
                            foods_str = ", ".join(res.foods_detected) if res.foods_detected else "식단 기록"
                            if portion_ratio != 100:
                                foods_str += f" ({portion_ratio}% 섭취)"

                            ws_map["meal_logs"].append_row([
                                now_ts,
                                user_id,
                                meal_slot,
                                foods_str,
                                str(adj_kcal),
                                str(adj_prot),
                                str(adj_carb),
                                str(adj_fat),
                                res.gi_burden_level,
                                res.coaching_feedback,
                                current_week_label,
                            ])
                            st.session_state["cached_records"]["meal"].append({
                                "timestamp": now_ts,
                                "user_id": user_id,
                                "meal_type": meal_slot,
                                "foods": foods_str,
                                "calories": adj_kcal,
                                "protein": adj_prot,
                                "carbs": adj_carb,
                                "fat": adj_fat,
                                "gi_burden": res.gi_burden_level,
                                "feedback": res.coaching_feedback,
                                "week_label": current_week_label,
                            })
                            st.session_state["last_ai_result"] = {
                                "type": "MEAL",
                                "foods": foods_str,
                                "kcal": adj_kcal,
                                "prot": adj_prot,
                                "carb": adj_carb,
                                "fat": adj_fat,
                                "gi": res.gi_burden_level,
                                "feedback": res.coaching_feedback,
                                "cat": res.recommended_category,
                            }
                            st.rerun()
                    except Exception as e:
                        st.error(f"AI 분석 중 일시적 지연이 발생했습니다. 잠시 후 다시 시도해 주세요. ({e})")

    st.markdown("##### ✍️ 사진이 없을 땐 텍스트 한 줄로 바로 기록")
    with st.form("text_meal_form", clear_on_submit=True):
        tc1, tc2 = st.columns([3, 1])
        with tc1:
            meal_text_input = st.text_input("섭취한 음식/영양제 입력", placeholder="예: 닭가슴살 1팩, 삶은 계란 2개, 아메리카노")
        with tc2:
            text_meal_slot = st.selectbox("구분", ["아침", "점심", "저녁", "간식·보충제"], key="txt_slot")
        btn_text_meal = st.form_submit_button("텍스트 식단 AI 분석 & 저장", use_container_width=True)

    if btn_text_meal and meal_text_input.strip():
        if not can_ai:
            st.error(f"일일 AI 분석 한도({DAILY_MEAL_AI_LIMIT}회)를 모두 사용하셨습니다. 내일 다시 이용해 주세요.")
        else:
            with st.spinner("텍스트 식단 영양소를 분석 중입니다..."):
                text_prompt = f"""
                당신은 GLP-1 비만치료제(마운자로 {current_dose_mg}mg, 투약 {days_elapsed}일 차) 투약자의 전문 영양 코치입니다.
                사용자 중점 관리 목표: {', '.join(saved_goals_valid)}
                [엄격한 주제 제한 규칙]
                - 오직 음식, 음료, 영양제, 식단 관리에 대해서만 분석하세요.
                - 만약 입력된 내용이 음식이나 영양 관리와 전혀 무관한 질문(코딩, 번역, 일반 잡담, 창작 등)이라면 `image_type`을 `'INVALID'`로 설정하고 수치는 모두 `0`, `coaching_feedback`에는 `"케어자로는 식단, 영양 및 체성분 관리 전용 AI 코치입니다. 섭취하신 음식이나 영양제 내용을 입력해 주세요."`라고만 반환하세요.

                사용자 입력: "{meal_text_input.strip()}"
                `image_type`은 `'MEAL'`로 설정하고 칼로리, 단백질, 탄수화물, 지방, 위장관 부담도, 맞춤 코칭을 반환하세요.
                """
                try:
                    resp = call_gemini_safe(client, [text_prompt], UnifiedAnalysisResult, temperature=0.2)
                    res = UnifiedAnalysisResult.model_validate_json(resp.text)
                    if res.image_type == "INVALID":
                        st.warning(res.coaching_feedback)
                    else:
                        now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")
                        foods_str = ", ".join(res.foods_detected) if res.foods_detected else meal_text_input.strip()
                        adj_kcal = round(res.calories_kcal, 1)
                        adj_prot = round(res.protein_g, 1)
                        adj_carb = round(res.carbs_g, 1)
                        adj_fat = round(res.fat_g, 1)

                        ws_map["meal_logs"].append_row([
                            now_ts,
                            user_id,
                            text_meal_slot,
                            foods_str,
                            str(adj_kcal),
                            str(adj_prot),
                            str(adj_carb),
                            str(adj_fat),
                            res.gi_burden_level,
                            res.coaching_feedback,
                            current_week_label,
                        ])
                        st.session_state["cached_records"]["meal"].append({
                            "timestamp": now_ts,
                            "user_id": user_id,
                            "meal_type": text_meal_slot,
                            "foods": foods_str,
                            "calories": adj_kcal,
                            "protein": adj_prot,
                            "carbs": adj_carb,
                            "fat": adj_fat,
                            "gi_burden": res.gi_burden_level,
                            "feedback": res.coaching_feedback,
                            "week_label": current_week_label,
                        })
                        st.session_state["last_ai_result"] = {
                            "type": "MEAL",
                            "foods": foods_str,
                            "kcal": adj_kcal,
                            "prot": adj_prot,
                            "gi": res.gi_burden_level,
                            "feedback": res.coaching_feedback,
                            "cat": res.recommended_category,
                        }
                        st.rerun()
                except Exception as e:
                    st.error(f"텍스트 분석 중 오류가 발생했습니다: {e}")

    if "last_ai_result" in st.session_state and st.session_state["last_ai_result"]:
        last_res = st.session_state["last_ai_result"]
        if last_res["type"] == "INBODY":
            d = last_res["data"]
            st.success(
                f"✅ **인바디 저장 완료** | 체중 **{d['weight_kg']}kg** · 골격근 **{d['skeletal_muscle_kg']}kg** · 체지방률 **{d['body_fat_pct']}%**\n\n"
                f"🩺 **AI 코칭:** {d['coaching_feedback']}"
            )
            render_curation_card(d.get("recommended_category", "WPI_PROTEIN"))
        else:
            st.success(
                f"✅ **식단 저장 완료 ({last_res['foods']})** | **{last_res['kcal']} kcal** · "
                f"탄수 **{last_res.get('carb', 0)}g** · 단백 **{last_res['prot']}g** · 지방 **{last_res.get('fat', 0)}g** · "
                f"위장 부담 **{last_res['gi']}**\n\n"
                f"🩺 **AI 코칭:** {last_res['feedback']}"
            )
            render_curation_card(last_res.get("cat", "WPI_PROTEIN"))

    st.divider()

    st.markdown("##### 🩺 오늘의 컨디션 & 부작용 체크")
    today_cond = next((c for c in cond_records if c.get("date") == today_str), None)
    default_syms = [s.strip() for s in today_cond.get("gi_symptoms", "").split(",") if s.strip()] if today_cond else []
    default_energy = int(safe_float(today_cond.get("energy_level", 3), 3.0)) if today_cond else 3
    default_memo = today_cond.get("memo", "") if today_cond else ""

    with st.form("condition_form"):
        syms = st.multiselect(
            "오늘 느껴진 증상 (복수 선택 가능)",
            ["특이증상 없음", "메스꺼움·울렁거림", "속쓰림·역류", "더부룩함·소화불량", "변비", "피로감·어지럼증"],
            default=default_syms if default_syms else ["특이증상 없음"],
        )
        energy_lvl = st.slider("오늘 전반적 컨디션 점수 (1: 매우 힘듦 ~ 5: 최상)", 1, 5, default_energy)
        cond_memo = st.text_input("특이사항 메모", value=default_memo, placeholder="예: 아침 공복에 물 마시니 속이 편해짐")
        if st.form_submit_button("컨디션 저장", use_container_width=True):
            now_ts = now_kst().strftime("%Y-%m-%d %H:%M:%S")
            syms_str = ", ".join(syms)
            rows = ws_map["condition_logs"].get_all_values()
            updated = False
            if len(rows) > 1:
                h = rows[0]
                u_i = h.index("user_id") if "user_id" in h else 1
                d_i = h.index("date") if "date" in h else 2
                for idx, r in enumerate(rows[1:], start=2):
                    if len(r) > max(u_i, d_i) and r[u_i] == user_id and r[d_i] == today_str:
                        ws_map["condition_logs"].update(
                            f"A{idx}:G{idx}",
                            [[now_ts, user_id, today_str, syms_str, str(energy_lvl), cond_memo, current_week_label]],
                        )
                        updated = True
                        break
            if not updated:
                ws_map["condition_logs"].append_row([
                    now_ts, user_id, today_str, syms_str, str(energy_lvl), cond_memo, current_week_label
                ])
            new_cond_obj = {
                "timestamp": now_ts,
                "user_id": user_id,
                "date": today_str,
                "gi_symptoms": syms_str,
                "energy_level": str(energy_lvl),
                "memo": cond_memo,
                "week_label": current_week_label,
            }
            c_list = st.session_state["cached_records"]["cond"]
            replaced = False
            for idx_c, item_c in enumerate(c_list):
                if item_c.get("date") == today_str:
                    c_list[idx_c] = new_cond_obj
                    replaced = True
                    break
            if not replaced:
                c_list.append(new_cond_obj)
            st.success("오늘의 컨디션이 저장되었습니다.")
            st.rerun()

    with st.expander("↩️ 오늘 입력 내역 확인 및 오입력 되돌리기"):
        undo_target = st.selectbox(
            "삭제할 최근 기록 항목 선택",
            ["식단 기록 (meal_logs)", "수분 기록 (water_logs)", "인바디 기록 (inbody_logs)", "주사 기록 (dose_logs)"],
        )
        t_key = undo_target.split("(")[1].replace(")", "")
        mem_key_map = {
            "meal_logs": "meal",
            "water_logs": "water",
            "inbody_logs": "inbody",
            "dose_logs": "dose",
        }
        if st.button("선택한 항목의 가장 최근 1건 삭제", type="secondary", use_container_width=True):
            ws = ws_map[t_key]
            rows = ws.get_all_values()
            deleted = False
            if len(rows) > 1:
                u_col = rows[0].index("user_id") if "user_id" in rows[0] else 1
                for idx in range(len(rows) - 1, 0, -1):
                    if len(rows[idx]) > u_col and rows[idx][u_col] == user_id:
                        ws.delete_rows(idx + 1)
                        deleted = True
                        break
            if deleted:
                m_key = mem_key_map[t_key]
                if st.session_state["cached_records"][m_key]:
                    st.session_state["cached_records"][m_key].pop()
                st.session_state.pop("last_ai_result", None)
                st.success("가장 최근 1건이 삭제되었습니다.")
                st.rerun()
            else:
                st.info("삭제할 기록이 없습니다.")


# ------------------------------------------
# TAB 2: 주별 상세 기록 & 주간 AI 진단
# ------------------------------------------
with tab_weekly:
    all_weeks = sorted(
        list(
            {current_week_label}
            | {r.get("week_label", "") for r in dose_records if r.get("week_label")}
            | {r.get("week_label", "") for r in meal_records if r.get("week_label")}
            | {r.get("week_label", "") for r in water_records if r.get("week_label")}
            | {r.get("week_label", "") for r in ib_records if r.get("week_label")}
            | {r.get("week_label", "") for r in cond_records if r.get("week_label")}
        ),
        reverse=True,
    )
    selected_week = st.selectbox("조회할 주차 선택", all_weeks, index=0)

    def match_week(rec: dict, target_w: str) -> bool:
        ts = str(rec.get("timestamp") or rec.get("dose_datetime") or "").strip()
        if len(ts) >= 10:
            try:
                dt_obj = datetime.strptime(ts[:10], "%Y-%m-%d").date()
                return get_week_label(dt_obj) == target_w
            except ValueError:
                pass
        wl = str(rec.get("week_label") or rec.get("주차") or "").strip()
        return wl == target_w

    def extract_valid_week(rec: dict) -> str:
        ts = str(rec.get("timestamp") or rec.get("dose_datetime") or "").strip()
        if len(ts) >= 10:
            try:
                return get_week_label(datetime.strptime(ts[:10], "%Y-%m-%d").date())
            except ValueError:
                pass
        return str(rec.get("week_label") or "").strip()

    all_weeks = sorted(
        list(
            {current_week_label}
            | {extract_valid_week(r) for r in (dose_records + meal_records + water_records + ib_records + cond_records) if extract_valid_week(r)}
        ),
        reverse=True,
    )

    w_doses = [r for r in dose_records if match_week(r, selected_week)]
    w_meals = [r for r in meal_records if match_week(r, selected_week)]
    w_waters = [r for r in water_records if match_week(r, selected_week)]
    w_ibs = [r for r in ib_records if match_week(r, selected_week)]
    w_conds = [r for r in cond_records if match_week(r, selected_week)]

    if w_meals:
        df_wm = pd.DataFrame(w_meals)
        for col in ["calories", "protein", "carbs", "fat"]:
            if col not in df_wm.columns:
                df_wm[col] = 0.0
            df_wm[col] = pd.to_numeric(df_wm[col], errors="coerce").fillna(0)
        df_wm["날짜"] = df_wm["timestamp"].astype(str).str[:10]
        daily_m = df_wm.groupby("날짜", as_index=False)[["calories", "protein", "carbs", "fat"]].sum()
        avg_kcal = int(daily_m["calories"].mean())
        avg_prot = round(daily_m["protein"].mean(), 1)
    else:
        daily_m = pd.DataFrame()
        avg_kcal, avg_prot = 0, 0.0

    if w_waters:
        df_ww = pd.DataFrame(w_waters)
        df_ww["amount_ml"] = pd.to_numeric(df_ww["amount_ml"], errors="coerce").fillna(0)
        df_ww["날짜"] = df_ww["timestamp"].astype(str).str[:10]
        df_w_daily = df_ww.groupby("날짜", as_index=False)["amount_ml"].sum()
        avg_water = int(df_w_daily["amount_ml"].mean())
    else:
        df_w_daily = pd.DataFrame()
        avg_water = 0

    wc1, wc2, wc3, wc4 = st.columns(4)
    wc1.metric("주간 투약 횟수", f"{len(w_doses)} 회")
    wc2.metric("일평균 열량", f"{avg_kcal:,} kcal")
    wc3.metric("일평균 단백질", f"{avg_prot} g")
    wc4.metric("일평균 수분", f"{avg_water:,} ml")

    if not daily_m.empty:
        st.markdown("##### 📊 일별 칼로리 & 단백질 섭취 추이")
        c_chart1, c_chart2 = st.columns(2)
        with c_chart1:
            kcal_bar = (
                alt.Chart(daily_m)
                .mark_bar(color="#0284C7", cornerRadiusTopLeft=6, cornerRadiusTopRight=6)
                .encode(
                    x=alt.X("날짜:N", title="날짜"),
                    y=alt.Y("calories:Q", title="열량 (kcal)"),
                    tooltip=["날짜", "calories"],
                )
                .properties(height=180)
            )
            st.altair_chart(kcal_bar, use_container_width=True)
        with c_chart2:
            prot_bar = (
                alt.Chart(daily_m)
                .mark_bar(color="#0D9488", cornerRadiusTopLeft=6, cornerRadiusTopRight=6)
                .encode(
                    x=alt.X("날짜:N", title="날짜"),
                    y=alt.Y("protein:Q", title="단백질 (g)"),
                    tooltip=["날짜", "protein"],
                )
                .properties(height=180)
            )
            st.altair_chart(prot_bar, use_container_width=True)

    if not df_w_daily.empty:
        st.markdown("##### 💧 일별 수분 섭취량 추이")
        water_bar = (
            alt.Chart(df_w_daily)
            .mark_bar(color="#38BDF8", cornerRadiusTopLeft=6, cornerRadiusTopRight=6)
            .encode(
                x=alt.X("날짜:N", title="날짜"),
                y=alt.Y("amount_ml:Q", title="수분 섭취량 (ml)"),
                tooltip=["날짜", "amount_ml"],
            )
            .properties(height=170)
        )
        st.altair_chart(water_bar, use_container_width=True)

    if w_doses:
        st.markdown("##### 💉 주간 투약 이력")
        df_wd = pd.DataFrame(w_doses)[["dose_datetime", "dose_mg", "injection_site"]]
        df_wd.columns = ["투약 일시", "용량(mg)", "주사 부위"]
        st.dataframe(df_wd, use_container_width=True, hide_index=True)

    if w_meals:
        st.markdown("##### 🍽️ 주간 식단 상세 로그")
        df_show = pd.DataFrame(w_meals)
        for req_c in ["timestamp", "meal_type", "foods", "calories", "protein", "carbs", "fat", "gi_burden"]:
            if req_c not in df_show.columns:
                df_show[req_c] = ""
        df_show = df_show[["timestamp", "meal_type", "foods", "calories", "protein", "carbs", "fat", "gi_burden"]]
        df_show.columns = ["일시", "구분", "음식/영양제", "칼로리", "단백질(g)", "탄수(g)", "지방(g)", "위장부담"]
        st.dataframe(df_show, use_container_width=True, hide_index=True)

    if w_ibs:
        st.markdown("##### ⚖️ 주간 인바디 변화 & 측정 기록")
        df_wib = pd.DataFrame(w_ibs)
        col_aliases = {
            "weight_kg": ["weight_kg", "weight", "체중", "체중(kg)"],
            "muscle_kg": ["muscle_kg", "skeletal_muscle_kg", "muscle", "골격근량", "골격근(kg)"],
            "fat_kg": ["fat_kg", "body_fat_mass_kg", "fat_mass", "체지방량", "체지방량(kg)"],
            "fat_pct": ["fat_pct", "body_fat_pct", "체지방률", "체지방률(%)"],
        }
        for std_col, candidates in col_aliases.items():
            matched_col = next((c for c in candidates if c in df_wib.columns), None)
            df_wib[std_col] = pd.to_numeric(df_wib[matched_col], errors="coerce").fillna(0) if matched_col else 0.0
        df_wib["날짜"] = df_wib["timestamp"].astype(str).str[:10]
        mask_w_fat = (df_wib["fat_kg"] <= 0) & (df_wib["weight_kg"] > 0) & (df_wib["fat_pct"] > 0)
        df_wib.loc[mask_w_fat, "fat_kg"] = (df_wib.loc[mask_w_fat, "weight_kg"] * df_wib.loc[mask_w_fat, "fat_pct"] / 100.0).round(2)

        last_w = df_wib["weight_kg"].iloc[-1]
        last_m = df_wib["muscle_kg"].iloc[-1]
        last_f = df_wib["fat_kg"].iloc[-1]
        last_fp = df_wib["fat_pct"].iloc[-1]

        if len(df_wib) >= 2:
            base_w, base_m, base_f, base_fp = (
                df_wib["weight_kg"].iloc[0],
                df_wib["muscle_kg"].iloc[0],
                df_wib["fat_kg"].iloc[0],
                df_wib["fat_pct"].iloc[0],
            )
            delta_label = "주간 첫 측정 대비"
        else:
            prev_ibs = [r for r in ib_records if str(r.get("timestamp", "")) < str(df_wib["timestamp"].iloc[0])]
            if prev_ibs:
                df_prev = pd.DataFrame(prev_ibs)
                for std_col, candidates in col_aliases.items():
                    m_col = next((c for c in candidates if c in df_prev.columns), None)
                    df_prev[std_col] = pd.to_numeric(df_prev[m_col], errors="coerce").fillna(0) if m_col else 0.0
                base_w, base_m, base_f, base_fp = (
                    df_prev["weight_kg"].iloc[-1],
                    df_prev["muscle_kg"].iloc[-1],
                    df_prev["fat_kg"].iloc[-1],
                    df_prev["fat_pct"].iloc[-1],
                )
                delta_label = "직전 측정 대비"
            else:
                base_w, base_m, base_f, base_fp = last_w, last_m, last_f, last_fp
                delta_label = "첫 측정 기준"

        st.caption(f"변화량 기준: {delta_label}")
        wic1, wic2, wic3, wic4 = st.columns(4)
        wic1.metric("체중", f"{last_w:.1f} kg", f"{last_w - base_w:+.1f} kg", delta_color="inverse")
        wic2.metric("골격근량", f"{last_m:.1f} kg", f"{last_m - base_m:+.1f} kg")
        wic3.metric("체지방량", f"{last_f:.1f} kg", f"{last_f - base_f:+.1f} kg", delta_color="inverse")
        wic4.metric("체지방률", f"{last_fp:.1f} %", f"{last_fp - base_fp:+.1f} %", delta_color="inverse")

        if len(df_wib) >= 2:
            df_wmelt = df_wib.melt(
                id_vars=["날짜"],
                value_vars=["weight_kg", "muscle_kg", "fat_kg"],
                var_name="지표",
                value_name="수치(kg)",
            )
            df_wmelt["지표"] = df_wmelt["지표"].map({
                "weight_kg": "체중(kg)",
                "muscle_kg": "골격근량(kg)",
                "fat_kg": "체지방량(kg)",
            })
            w_ib_chart = (
                alt.Chart(df_wmelt)
                .mark_line(point=True, strokeWidth=2.5)
                .encode(
                    x=alt.X("날짜:N", title="측정일"),
                    y=alt.Y("수치(kg):Q", title="무게 (kg)", scale=alt.Scale(zero=False)),
                    color=alt.Color("지표:N", scale=alt.Scale(range=["#0F172A", "#0D9488", "#F59E0B"])),
                    tooltip=["날짜", "지표", "수치(kg)"],
                )
                .properties(height=190)
            )
            st.altair_chart(w_ib_chart, use_container_width=True)

        df_wib_show = df_wib[["timestamp", "weight_kg", "muscle_kg", "fat_kg", "fat_pct"]]
        df_wib_show.columns = ["측정일시", "체중(kg)", "골격근(kg)", "체지방량(kg)", "체지방률(%)"]
        st.dataframe(df_wib_show, use_container_width=True, hide_index=True)

    if w_conds:
        st.markdown("##### 🩺 주간 컨디션 & 부작용 기록")
        df_wc = pd.DataFrame(w_conds)[["date", "gi_symptoms", "energy_level", "memo"]]
        df_wc.columns = ["날짜", "증상", "컨디션(1~5)", "메모"]
        st.dataframe(df_wc, use_container_width=True, hide_index=True)

    report_quota_key = f"ai_report_cnt_{now_kst().date().strftime('%Y-%m-%d')}"
    st.session_state.setdefault(report_quota_key, 0)
    weekly_cache_key = f"weekly_report_{selected_week}"

    if st.button(f"🧠 {selected_week} AI 주간 정밀 진단 받기", key="btn_weekly_ai", type="primary", use_container_width=True):
        if weekly_cache_key in st.session_state:
            st.info("이미 생성된 이번 주 진단 리포트를 불러왔습니다.")
        elif (not is_admin_user) and st.session_state[report_quota_key] >= DAILY_REPORT_AI_LIMIT:
            st.warning(f"주간·월간 AI 정밀 진단은 하루 최대 {DAILY_REPORT_AI_LIMIT}회까지만 생성할 수 있습니다.")
        else:
            with st.spinner(f"{selected_week} 데이터를 분석하여 맞춤 코칭 리포트를 생성 중입니다..."):
                payload = {
                    "week": selected_week,
                    "dose_mg": current_dose_mg,
                    "goals": saved_goals_valid,
                    "doses": w_doses,
                    "avg_kcal": avg_kcal,
                    "avg_protein_g": avg_prot,
                    "target_protein_g": target_protein_g,
                    "avg_water_ml": avg_water,
                    "inbody_logs": w_ibs,
                    "condition_logs": w_conds,
                }
                rep_prompt = f"""
                당신은 GLP-1 비만치료제(마운자로) 전문 의료·영양 데이터 분석가입니다.
                아래 주간 데이터만 분석하여 환자에게 실질적인 주간 정밀 진단 리포트를 작성하세요.
                데이터: {json.dumps(payload, ensure_ascii=False)}
                """
                try:
                    resp = call_gemini_safe(client, [rep_prompt], PeriodReportResult, temperature=0.25)
                    st.session_state[weekly_cache_key] = PeriodReportResult.model_validate_json(resp.text).model_dump()
                    st.session_state[report_quota_key] += 1
                except Exception as e:
                    st.error(f"주간 리포트 생성 오류: {e}")

    if weekly_cache_key in st.session_state:
        rep = st.session_state[weekly_cache_key]
        st.success(f"**📌 {rep['summary_headline']}**")
        st.write(f"- **체성분 평가:** {rep['muscle_fat_assessment']}")
        st.write(f"- **영양·수분 분석:** {rep['nutrition_hydration_review']}")
        st.write(f"- **주기·컨디션 연관성:** {rep['side_effect_correlation']}")
        st.markdown("**✅ 다음 주 핵심 실행 플랜**")
        for idx_p, act in enumerate(rep["next_action_plan"], 1):
            st.write(f"{idx_p}. {act}")
        render_curation_card(rep.get("recommended_category", "WPI_PROTEIN"))


# ------------------------------------------
# TAB 3: 월간 전체 모니터링 & 진료 브리핑
# ------------------------------------------
with tab_monthly:
    all_months = sorted(
        list(
            {now_kst().date().strftime("%Y-%m")}
            | {str(r.get("timestamp", ""))[:7] for r in ib_records if len(str(r.get("timestamp", ""))) >= 7}
            | {str(r.get("timestamp", ""))[:7] for r in meal_records if len(str(r.get("timestamp", ""))) >= 7}
            | {str(r.get("dose_datetime", ""))[:7] for r in dose_records if len(str(r.get("dose_datetime", ""))) >= 7}
        ),
        reverse=True,
    )
    selected_month = st.selectbox("조회할 월 선택", all_months, index=0)

    m_ibs = [r for r in ib_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_meals = [r for r in meal_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_waters = [r for r in water_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_doses = [r for r in dose_records if str(r.get("dose_datetime", "")).startswith(selected_month)]
    m_conds = [r for r in cond_records if str(r.get("date", "")).startswith(selected_month)]

    if m_meals:
        df_mm = pd.DataFrame(m_meals)
        cal_col = next((c for c in ["calories", "calories_kcal", "kcal", "칼로리"] if c in df_mm.columns), None)
        prot_col = next((c for c in ["protein", "protein_g", "단백질"] if c in df_mm.columns), None)
        df_mm["calories"] = pd.to_numeric(df_mm[cal_col], errors="coerce").fillna(0) if cal_col else 0.0
        df_mm["protein"] = pd.to_numeric(df_mm[prot_col], errors="coerce").fillna(0) if prot_col else 0.0
        df_mm["날짜"] = df_mm["timestamp"].astype(str).str[:10]
        m_daily_meal = df_mm.groupby("날짜", as_index=False)[["calories", "protein"]].sum()
        m_avg_kcal = int(m_daily_meal["calories"].mean())
        m_avg_prot = round(m_daily_meal["protein"].mean(), 1)
    else:
        m_daily_meal = pd.DataFrame()
        m_avg_kcal, m_avg_prot = 0, 0.0

    if m_waters:
        df_mw = pd.DataFrame(m_waters)
        df_mw["amount_ml"] = pd.to_numeric(df_mw["amount_ml"], errors="coerce").fillna(0)
        df_mw["날짜"] = df_mw["timestamp"].astype(str).str[:10]
        m_daily_water = df_mw.groupby("날짜", as_index=False)["amount_ml"].sum()
        m_avg_water = int(m_daily_water["amount_ml"].mean())
    else:
        m_avg_water = 0

    mc1, mc2, mc3, mc4 = st.columns(4)
    mc1.metric("월간 총 투약", f"{len(m_doses)} 회")
    mc2.metric("월 일평균 열량", f"{m_avg_kcal:,} kcal")
    mc3.metric("월 일평균 단백질", f"{m_avg_prot} g")
    mc4.metric("월 일평균 수분", f"{m_avg_water:,} ml")

    if m_ibs:
        df_ib = pd.DataFrame(m_ibs)
        col_aliases = {
            "weight_kg": ["weight_kg", "weight", "체중", "체중(kg)"],
            "muscle_kg": ["muscle_kg", "skeletal_muscle_kg", "muscle", "골격근량", "골격근(kg)"],
            "fat_kg": ["fat_kg", "body_fat_mass_kg", "fat_mass", "체지방량", "체지방량(kg)"],
            "fat_pct": ["fat_pct", "body_fat_pct", "체지방률", "체지방률(%)"],
        }
        for std_col, candidates in col_aliases.items():
            matched_col = next((c for c in candidates if c in df_ib.columns), None)
            if matched_col:
                df_ib[std_col] = pd.to_numeric(df_ib[matched_col], errors="coerce").fillna(0)
            else:
                df_ib[std_col] = 0.0
        df_ib["날짜"] = df_ib["timestamp"].astype(str).str[:10]

        mask_calc_fat = (df_ib["fat_kg"] <= 0) & (df_ib["weight_kg"] > 0) & (df_ib["fat_pct"] > 0)
        df_ib.loc[mask_calc_fat, "fat_kg"] = (df_ib.loc[mask_calc_fat, "weight_kg"] * df_ib.loc[mask_calc_fat, "fat_pct"] / 100.0).round(2)

        first_w, last_w = df_ib["weight_kg"].iloc[0], df_ib["weight_kg"].iloc[-1]
        first_m, last_m = df_ib["muscle_kg"].iloc[0], df_ib["muscle_kg"].iloc[-1]
        first_f, last_f = df_ib["fat_kg"].iloc[0], df_ib["fat_kg"].iloc[-1]
        first_fp, last_fp = df_ib["fat_pct"].iloc[0], df_ib["fat_pct"].iloc[-1]

        ic1, ic2, ic3, ic4 = st.columns(4)
        ic1.metric("체중 변화", f"{last_w:.1f} kg", f"{last_w - first_w:+.1f} kg", delta_color="inverse")
        ic2.metric("골격근량 변화", f"{last_m:.1f} kg", f"{last_m - first_m:+.1f} kg")
        ic3.metric("체지방량 변화", f"{last_f:.1f} kg", f"{last_f - first_f:+.1f} kg", delta_color="inverse")
        ic4.metric("체지방률 변화", f"{last_fp:.1f} %", f"{last_fp - first_fp:+.1f} %", delta_color="inverse")

        st.markdown("##### 📈 월간 체중 · 골격근 · 체지방 추이")
        df_melt = df_ib.melt(
            id_vars=["날짜"],
            value_vars=["weight_kg", "muscle_kg", "fat_kg"],
            var_name="지표",
            value_name="수치(kg)",
        )
        name_map = {"weight_kg": "체중(kg)", "muscle_kg": "골격근량(kg)", "fat_kg": "체지방량(kg)"}
        df_melt["지표"] = df_melt["지표"].map(name_map)
        ib_chart = (
            alt.Chart(df_melt)
            .mark_line(point=True, strokeWidth=2.5)
            .encode(
                x=alt.X("날짜:N", title="측정일"),
                y=alt.Y("수치(kg):Q", title="무게 (kg)", scale=alt.Scale(zero=False)),
                color=alt.Color("지표:N", scale=alt.Scale(range=["#0F172A", "#0D9488", "#F59E0B"])),
                tooltip=["날짜", "지표", "수치(kg)"],
            )
            .properties(height=230)
        )
        st.altair_chart(ib_chart, use_container_width=True)

        st.markdown("##### 📋 월간 인바디 전체 기록표")
        df_ib_show = df_ib[["timestamp", "weight_kg", "muscle_kg", "fat_kg", "fat_pct"]]
        df_ib_show.columns = ["측정일시", "체중(kg)", "골격근량(kg)", "체지방량(kg)", "체지방률(%)"]
        st.dataframe(df_ib_show, use_container_width=True, hide_index=True)
    else:
        st.info(f"{selected_month}월에 등록된 인바디 기록이 없습니다. 오늘 탭에서 인바디 결과지를 업로드해 보세요.")

    if not m_daily_meal.empty:
        st.markdown("##### 📊 월간 일별 섭취 열량 추이")
        m_line = (
            alt.Chart(m_daily_meal)
            .mark_area(line={"color": "#0D9488", "width": 2}, color="rgba(13, 148, 136, 0.2)")
            .encode(
                x=alt.X("날짜:N", title="날짜"),
                y=alt.Y("calories:Q", title="일일 열량 (kcal)"),
                tooltip=["날짜", "calories", "protein"],
            )
            .properties(height=180)
        )
        st.altair_chart(m_line, use_container_width=True)

    if m_doses:
        st.markdown("##### 💉 월간 투약 용량 및 주사 부위 이력")
        df_md = pd.DataFrame(m_doses)[["dose_datetime", "dose_mg", "injection_site", "week_label"]]
        df_md.columns = ["투약 일시", "용량(mg)", "주사 부위", "주차"]
        st.dataframe(df_md, use_container_width=True, hide_index=True)

    monthly_cache_key = f"monthly_report_{selected_month}"
    if st.button(f"🧠 {selected_month}월 AI 종합 분석 및 병원 진료 브리핑 생성", key="btn_monthly_ai", type="primary", use_container_width=True):
        if monthly_cache_key in st.session_state:
            st.info("이미 생성된 월간 브리핑을 불러왔습니다.")
        elif (not is_admin_user) and st.session_state[report_quota_key] >= DAILY_REPORT_AI_LIMIT:
            st.warning(f"주간·월간 AI 정밀 진단은 하루 최대 {DAILY_REPORT_AI_LIMIT}회까지만 생성할 수 있습니다.")
        else:
            with st.spinner(f"{selected_month}월 전체 기록을 종합 분석 중입니다..."):
                m_payload = {
                    "month": selected_month,
                    "current_dose_mg": current_dose_mg,
                    "goals": saved_goals_valid,
                    "dose_history": m_doses,
                    "inbody_history": m_ibs,
                    "avg_kcal": m_avg_kcal,
                    "avg_protein_g": m_avg_prot,
                    "avg_water_ml": m_avg_water,
                    "condition_logs": m_conds,
                }
                m_prompt = f"""
                당신은 비만대사 클리닉 진료 보조 AI입니다.
                환자가 담당 의사에게 보여줄 수 있도록 {selected_month}월 투약 경과, 체성분 변화(근손실 대비 체지방 감량 비율), 용량 유지/증량 참고 포인트를 객관적으로 브리핑하세요.
                데이터: {json.dumps(m_payload, ensure_ascii=False)}
                """
                try:
                    resp = call_gemini_safe(client, [m_prompt], PeriodReportResult, temperature=0.25)
                    st.session_state[monthly_cache_key] = PeriodReportResult.model_validate_json(resp.text).model_dump()
                    st.session_state[report_quota_key] += 1
                except Exception as e:
                    st.error(f"월간 브리핑 생성 오류: {e}")

    if monthly_cache_key in st.session_state:
        m_rep = st.session_state[monthly_cache_key]
        st.success(f"**🏥 {selected_month}월 진료 참고 브리핑: {m_rep['summary_headline']}**")
        st.write(f"- **체성분 변화 요약:** {m_rep['muscle_fat_assessment']}")
        st.write(f"- **영양·수분 순응도:** {m_rep['nutrition_hydration_review']}")
        st.write(f"- **부작용 및 내약성:** {m_rep['side_effect_correlation']}")
        st.markdown("**📋 다음 달 관리 권고사항**")
        for idx_m, act in enumerate(m_rep["next_action_plan"], 1):
            st.write(f"{idx_m}. {act}")
        render_curation_card(m_rep.get("recommended_category", "WPI_PROTEIN"))

# ==========================================
# 8. 하단 공통 의료 면책 및 제휴 안내 문구
# ==========================================
render_footer_disclaimer()
