import os
import json
import hashlib
from datetime import datetime, date
import pandas as pd
import altair as alt
import streamlit as st
from PIL import Image
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
import gspread
from google.oauth2.service_account import Credentials

# 1. 페이지 설정
st.set_page_config(page_title="케어자로 - GLP-1 식단·인바디·부작용 코치", page_icon="💉", layout="centered")

# 2. Secrets 또는 환경변수 안전 로드
api_key = os.getenv("GEMINI_API_KEY", "")
try:
    if "GEMINI_API_KEY" in st.secrets:
        api_key = st.secrets["GEMINI_API_KEY"]
except Exception:
    pass

if not api_key:
    api_key = st.sidebar.text_input("Gemini API Key", type="password")
if not api_key:
    st.warning("좌측 사이드바에 Gemini API Key를 입력하거나 Secrets에 등록해 주세요.")
    st.stop()

client = genai.Client(api_key=api_key)

# 3. Google Sheets 연결 및 6개 탭 자동 초기화
@st.cache_resource
def get_gsheet_worksheets():
    try:
        if "gcp_service_account" not in st.secrets or "SHEET_ID" not in st.secrets:
            return None, None, None, None, None, None, "Secrets에 gcp_service_account 또는 SHEET_ID가 등록되지 않았습니다."
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(st.secrets["SHEET_ID"])
        
        # meal_logs 탭
        try:
            meal_ws = sh.worksheet("meal_logs")
        except gspread.WorksheetNotFound:
            meal_ws = sh.add_worksheet(title="meal_logs", rows=1000, cols=16)
        if not meal_ws.row_values(1):
            meal_ws.append_row([
                "timestamp", "user_id", "weight_kg", "dose_mg", "days_elapsed",
                "active_mg", "symptoms", "foods", "calories", "protein_g",
                "carbs_g", "fat_g", "gi_burden", "curation_category", "week_label"
            ])
            
        # inbody_logs 탭
        try:
            inbody_ws = sh.worksheet("inbody_logs")
        except gspread.WorksheetNotFound:
            inbody_ws = sh.add_worksheet(title="inbody_logs", rows=1000, cols=11)
        if not inbody_ws.row_values(1):
            inbody_ws.append_row([
                "timestamp", "user_id", "weight_kg", "skeletal_muscle_kg",
                "body_fat_kg", "body_fat_pct", "bmr_kcal", "coaching_feedback", "week_label", "bmi"
            ])

        # water_logs 탭
        try:
            water_ws = sh.worksheet("water_logs")
        except gspread.WorksheetNotFound:
            water_ws = sh.add_worksheet(title="water_logs", rows=1000, cols=6)
        if not water_ws.row_values(1):
            water_ws.append_row(["timestamp", "user_id", "amount_ml", "week_label"])

        # user_settings 탭 (비밀번호 해시 + 신장 + 관심사 영구 저장)
        try:
            settings_ws = sh.worksheet("user_settings")
        except gspread.WorksheetNotFound:
            settings_ws = sh.add_worksheet(title="user_settings", rows=200, cols=9)
        if not settings_ws.row_values(1):
            settings_ws.append_row([
                "user_id", "dose_mg", "last_dose_date", "weeks_used", "updated_at", "password_hash", "height_cm", "interests"
            ])

        # injection_logs 탭
        try:
            injection_ws = sh.worksheet("injection_logs")
        except gspread.WorksheetNotFound:
            injection_ws = sh.add_worksheet(title="injection_logs", rows=1000, cols=8)
        if not injection_ws.row_values(1):
            injection_ws.append_row([
                "timestamp", "user_id", "injected_at", "dose_mg", "site", "memo", "week_label"
            ])

        # condition_logs 탭 (일별 컨디션·부작용 자동 덮어쓰기 저장용)
        try:
            condition_ws = sh.worksheet("condition_logs")
        except gspread.WorksheetNotFound:
            condition_ws = sh.add_worksheet(title="condition_logs", rows=1000, cols=7)
        if not condition_ws.row_values(1):
            condition_ws.append_row([
                "date", "timestamp", "user_id", "dose_mg", "days_elapsed", "symptoms", "week_label"
            ])
            
        return meal_ws, inbody_ws, water_ws, settings_ws, injection_ws, condition_ws, None
    except Exception as e:
        return None, None, None, None, None, None, str(e)

meal_ws, inbody_ws, water_ws, settings_ws, injection_ws, condition_ws, sheet_error = get_gsheet_worksheets()

def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.strip().encode("utf-8")).hexdigest()
    
@st.cache_data(ttl=15, show_spinner=False)
def load_sheet_records_cached(sheet_title: str) -> list[dict]:
    ws_map = {
        "meal_logs": meal_ws,
        "inbody_logs": inbody_ws,
        "water_logs": water_ws,
        "user_settings": settings_ws,
        "injection_logs": injection_ws,
        "condition_logs": condition_ws,
    }
    ws = ws_map.get(sheet_title)
    if ws is None:
        return []
    try:
        rows = ws.get_all_values()
        if len(rows) < 2:
            return []
        headers = [h.strip() for h in rows[0]]
        result = []
        for row in rows[1:]:
            item = {}
            for idx, h in enumerate(headers):
                if h:
                    item[h] = row[idx] if idx < len(row) else ""
            result.append(item)
        return result
    except Exception:
        return []

def safe_get_records(ws) -> list[dict]:
    if ws is None:
        return []
    return load_sheet_records_cached(ws.title)

def clear_sheet_cache():
    load_sheet_records_cached.clear()

def delete_user_account(ws_list: list, uid: str):
    for ws in ws_list:
        if ws is None:
            continue
        try:
            rows = ws.get_all_values()
            if len(rows) < 2:
                continue
            headers = [h.strip() for h in rows[0]]
            if "user_id" not in headers:
                continue
            uid_col = headers.index("user_id")
            
            # 행 번호가 밀리지 않도록 뒤쪽(아래) 행부터 역순 삭제
            rows_to_delete = [
                idx for idx, r in enumerate(rows[1:], start=2)
                if uid_col < len(r) and str(r[uid_col]).strip() == uid
            ]
            for r_idx in sorted(rows_to_delete, reverse=True):
                ws.delete_rows(r_idx)
        except Exception as e:
            st.error(f"데이터 삭제 중 오류 발생 ({ws.title}): {e}")

# 사용자 설정 저장/업데이트 함수
def save_user_settings(ws, uid: str, d_mg: float, l_date: date, w_used: int, pw_hash: str = "", h_cm: float = 0.0, interests_str: str = ""):
    if ws is None:
        return
    try:
        records = ws.get_all_records()
        row_idx = None
        existing_hash = ""
        existing_height = 175.0
        existing_interests = ""
        for idx, r in enumerate(records, start=2):
            if str(r.get("user_id")) == uid:
                row_idx = idx
                existing_hash = str(r.get("password_hash", ""))
                if float(r.get("height_cm", 0) or 0) > 0:
                    existing_height = float(r.get("height_cm"))
                existing_interests = str(r.get("interests", ""))
                break
        final_hash = pw_hash if pw_hash else existing_hash
        final_height = h_cm if h_cm > 0 else existing_height
        final_interests = interests_str if interests_str else existing_interests
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        date_str = l_date.strftime("%Y-%m-%d")
        if row_idx:
            ws.update(f"A{row_idx}:H{row_idx}", [[uid, d_mg, date_str, w_used, now_str, final_hash, final_height, final_interests]])
        else:
            ws.append_row([uid, d_mg, date_str, w_used, now_str, final_hash, final_height, final_interests])
            clear_sheet_cache()
    except Exception as e:
        st.error(f"사용자 설정 저장 중 오류 발생: {e}")

# 일별 컨디션·부작용 자동 덮어쓰기 저장 함수 (중복 방지)
def upsert_daily_condition(ws, uid: str, d_mg: float, d_elapsed: int, sym_list: list[str], w_label: str):
    if ws is None:
        return
    try:
        today_d = date.today().strftime("%Y-%m-%d")
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sym_str = ", ".join(sym_list) if sym_list else "없음 (컨디션 양호)"
        
        records = ws.get_all_records()
        row_idx = None
        for idx, r in enumerate(records, start=2):
            if str(r.get("user_id")) == uid and str(r.get("date")) == today_d:
                row_idx = idx
                break
                
        row_data = [today_d, now_str, uid, d_mg, d_elapsed, sym_str, w_label]
        if row_idx:
            ws.update(f"A{row_idx}:G{row_idx}", [row_data])
        else:
            ws.append_row(row_data)
            clear_sheet_cache()
    except Exception:
        pass

# 날짜 기준 주차 라벨 생성 함수
def get_week_label(dt_obj: date) -> str:
    week_num = (dt_obj.day - 1) // 7 + 1
    return f"{dt_obj.strftime('%Y-%m')} {week_num}주차"

# 4. 반감기(5일) 기반 체내 약물 잔존량 계산
def calculate_active_level(dose_mg: float, days_elapsed: float, weeks_on_dose: int = 4) -> tuple[float, str, str]:
    half_life = 5.0
    total_remaining = 0.0
    for w in range(weeks_on_dose):
        t = days_elapsed + (w * 7.0)
        if t >= 0:
            total_remaining += dose_mg * (0.5 ** (t / half_life))
            
    if days_elapsed <= 3:
        phase = "1~3일 차 (약효 피크 · 위 배출 지연기)"
        guide = "소화 속도가 가장 느린 시기입니다. 기름진 음식·과식을 피하고 수분과 흡수 빠른 단백질 위주로 소량씩 드세요."
    elif days_elapsed <= 5:
        phase = "4~5일 차 (약효 안정 · 집중 감량기)"
        guide = "컨디션이 가장 안정적인 골든타임입니다. 단백질·탄수화물 목표량을 채우면서 근력 운동 볼륨을 확보하세요."
    else:
        phase = "6~7일 차 (약효 감쇠 · 가짜 식욕 반등기)"
        guide = "혈중 농도가 떨어지며 식욕이 올라올 수 있습니다. 정제 탄수화물 대신 수분·식이섬유·단백질로 포만감을 먼저 채우세요."
        
    return round(total_remaining, 2), phase, guide

# AI 주간/월간 정밀 진단 리포트 생성 함수
def generate_period_ai_report(period_title: str, summary_payload: dict) -> str:
    prompt = f"""
    당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 데이터 영양·체성분 코치입니다.
    의학적 처방이나 임의 용량 변경 지시는 절대 하지 마세요.

    아래 제공된 사용자의 [{period_title}] 누적 데이터를 분석하여 한국어로 명확하고 실용적인 코칭 리포트를 작성하세요.

    [사용자 누적 데이터 요약]
    {json.dumps(summary_payload, ensure_ascii=False, indent=2)}

    [리포트 출력 형식 (마크다운)]
    1. **📊 {period_title} 핵심 요약:** 체중·골격근량·체지방 변화와 영양(단백질·수분) 달성률을 2~3문장으로 객관적 평가
    2. **🔍 부작용 및 근손실 패턴 진단:** 투약 용량·주사 부위·식단(고지방/저단백 여부)·수분 섭취량 간의 상관관계 분석 (사용자의 주요 관심사를 최우선으로 반영)
    3. **🎯 다음 주/다음 달 실천 액션 플랜 (3가지):** 구체적인 수치(단백질 g, 수분 ml, 부위 로테이션 등)를 포함한 실행 지침
    """
    try:
        res = client.models.generate_content(
            model="gemini-3.8-flash",
            contents=[prompt],
            config=types.GenerateContentConfig(temperature=0.3),
        )
        return res.text
    except Exception as e:
        return f"⚠️ AI 리포트 생성 중 오류가 발생했습니다: {e}"

# 5. 통합 AI 응답 스키마
class UnifiedAnalysisResult(BaseModel):
    image_type: str = Field(description="이미지 유형 판별: 음식/음료/영양제 사진이면 'MEAL', 인바디 앱 캡처나 체성분 결과지 사진이면 'INBODY' 반환")
    foods_detected: list[str] = Field(description="MEAL인 경우 인식된 음식명과 추정 중량 리스트, INBODY면 빈 리스트 []")
    calories: int = Field(description="MEAL인 경우 총 추정 칼로리 (kcal), INBODY면 0")
    protein_g: float = Field(description="MEAL인 경우 추정 단백질 (g), INBODY면 0.0")
    carbs_g: float = Field(description="MEAL인 경우 추정 탄수화물 (g), INBODY면 0.0")
    fat_g: float = Field(description="MEAL인 경우 추정 지방 (g), INBODY면 0.0")
    gi_burden: str = Field(description="MEAL인 경우 위장 부담도: 낮음, 보통, 높음 중 택1, INBODY면 '낮음'")
    weight_kg: float = Field(description="INBODY인 경우 추출된 체중 (kg), MEAL이면 0.0")
    skeletal_muscle_kg: float = Field(description="INBODY인 경우 추출된 골격근량 (kg), MEAL이면 0.0")
    body_fat_kg: float = Field(description="INBODY인 경우 추출된 체지방량 (kg), MEAL이면 0.0")
    body_fat_pct: float = Field(description="INBODY인 경우 추출된 체지방률 (%), MEAL이면 0.0")
    bmi: float = Field(description="INBODY인 경우 추출된 BMI (체질량지수, kg/m2, 없으면 0.0), MEAL이면 0.0")
    bmr_kcal: int = Field(description="INBODY인 경우 추출된 기초대사량 (kcal, 없으면 0), MEAL이면 0")
    coaching_feedback: str = Field(description="MEAL이면 주기·부작용·관심사 맞춤 식단 피드백, INBODY면 체중 대비 골격근량 유지 평가 및 단백질 목표 제안 (2~3문장)")
    curation_category: str = Field(description="가장 필요한 솔루션 카테고리 코드: WPI_PROTEIN, FIBER_MAGNESIUM, ELECTROLYTE, MEAL_KIT 중 택1")
    curation_reason: str = Field(description="해당 카테고리를 추천하는 영양학적 이유 (1문장)")

CURATION_CATALOG = {
    "WPI_PROTEIN": {
        "title": "소화 부담 없는 WPI 분리유청단백 셰이크 / 고단백 두유",
        "desc": "유당과 지방을 제거해 약효 피크기에도 더부룩함 없이 근손실을 방어합니다.",
        "link": "https://example.com/wpi-protein"
    },
    "FIBER_MAGNESIUM": {
        "title": "차전자피 식이섬유 + 마그네슘 글리시네이트",
        "desc": "GLP-1 특유의 위장 운동 저하로 인한 변비와 복부 팽만감을 부드럽게 완화합니다.",
        "link": "https://example.com/fiber-mag"
    },
    "ELECTROLYTE": {
        "title": "무설탕 전해질(일렉트로라이트) 파우더 + 활성형 멀티비타민",
        "desc": "식사량 급감으로 인한 탈수, 어지럼증, 만성 피로감을 빠르게 회복시킵니다.",
        "link": "https://example.com/electrolyte"
    },
    "MEAL_KIT": {
        "title": "1분 컷 저염 스팀 닭가슴살 & 고단백 식단 도시락",
        "desc": "조리 번거로움 없이 일일 최소 단백질 기준치를 정확하게 채워줍니다.",
        "link": "https://example.com/meal-kit"
    }
}

interest_options = [
    "💪 근손실 방어 & 체지방 감량",
    "🤢 위장 부작용 완화 (울렁거림·변비)",
    "🥗 간편식 & 외식 메뉴 가이드",
    "🏋️ 운동 병행 퍼포먼스",
    "💧 수분 & 피로·어지럼증 관리",
    "📉 정체기 돌파 & 유지어터 준비"
]

dose_options = [2.5, 5.0, 7.5, 10.0, 12.5, 15.0]

# --- UI 영역 ---
st.title("💉 케어자로")
st.caption("식단·인바디·수분까지 한 번에 관리하는 GLP-1 맞춤 코치")

if sheet_error:
    st.sidebar.warning(f"DB 미연동 모드: {sheet_error}")

if "auth_user" not in st.session_state:
    st.session_state["auth_user"] = None

# 로그인 / 신규 가입 화면
if not st.session_state["auth_user"]:
    auth_tab_login, auth_tab_signup = st.tabs(["🔑 기존 회원 로그인", "📝 신규 가입 (10초 컷)"])
    
    with auth_tab_login:
        with st.form("login_form"):
            st.caption("💡 브라우저의 **비밀번호 저장(자동 완성)**을 켜두시면 다음부터 1초 만에 접속됩니다. 닉네임·비밀번호 분실 시 카페 쪽지(관리자)로 문의해 주세요.")
            in_id = st.text_input("닉네임 코드", placeholder="가입 시 등록한 닉네임").strip()
            in_pw = st.text_input("비밀번호", type="password", placeholder="비밀번호 입력").strip()
            btn_login = st.form_submit_button("로그인하기", type="primary", use_container_width=True)
            
            if btn_login:
                if not in_id or not in_pw:
                    st.warning("닉네임과 비밀번호를 모두 입력해 주세요.")
                elif settings_ws is not None:
                    s_records = safe_get_records(settings_ws)
                    user_s = [r for r in s_records if str(r.get("user_id")) == in_id]
                    if not user_s:
                        st.error("등록되지 않은 닉네임입니다. '신규 가입' 탭에서 먼저 가입해 주세요.")
                    else:
                        stored_hash = str(user_s[-1].get("password_hash", "")).strip()
                        if not stored_hash:
                            if len(in_pw) < 8:
                                st.warning("보안을 위해 비밀번호는 8자리 이상으로 설정해 주세요.")
                                st.stop()
                            d_mg = float(user_s[-1].get("dose_mg", 5.0))
                            w_used = int(user_s[-1].get("weeks_used", 4))
                            d_str = str(user_s[-1].get("last_dose_date", ""))
                            l_dt = datetime.strptime(d_str[:10], "%Y-%m-%d").date() if len(d_str) >= 10 else date.today()
                            save_user_settings(settings_ws, in_id, d_mg, l_dt, w_used, hash_pw(in_pw))
                            st.session_state["auth_user"] = in_id
                            st.rerun()
                        elif stored_hash == hash_pw(in_pw):
                            st.session_state["auth_user"] = in_id
                            st.rerun()
                        else:
                            st.error("비밀번호가 일치하지 않습니다.")

    with auth_tab_signup:
        with st.form("signup_form"):
            st.caption("개인정보 보호를 위해 실명이나 연락처 대신 임의의 닉네임을 사용해 주세요.")
            new_id = st.text_input("사용할 닉네임 코드 *", placeholder="예: 다이어터01").strip()
            new_pw = st.text_input("비밀번호 설정 (8자리 이상 필수) *", type="password", placeholder="8자리 이상 입력").strip()
            
            sc1, sc2 = st.columns(2)
            with sc1:
                new_height = st.number_input("신장 (cm) * · BMI 자동계산용", min_value=130.0, max_value=220.0, value=170.0, step=0.5)
                new_dose = st.selectbox("현재 투약 용량 (mg)", dose_options, index=0)
            with sc2:
                new_dose_date = st.date_input("최근 주사일", value=date.today())
                new_weeks = st.number_input("현재 용량 유지 주차", min_value=1, max_value=52, value=1)
                
            new_interests = st.multiselect(
                "주요 관심사 · 관리 목표 (복수 선택 가능)",
                interest_options,
                default=["💪 근손실 방어 & 체지방 감량"]
            )
                
            btn_signup = st.form_submit_button("가입 완료 및 시작하기", type="primary", use_container_width=True)
            
            if btn_signup:
                if not new_id or not new_pw:
                    st.warning("닉네임과 비밀번호는 필수 입력 항목입니다.")
                elif len(new_pw) < 8:
                    st.warning("보안을 위해 비밀번호는 8자리 이상 입력해 주세요.")
                elif settings_ws is not None:
                    s_records = safe_get_records(settings_ws)
                    if any(str(r.get("user_id")) == new_id for r in s_records):
                        st.error("이미 사용 중인 닉네임입니다. 다른 닉네임을 입력해 주세요.")
                    else:
                        save_user_settings(
                            settings_ws,
                            new_id,
                            new_dose,
                            new_dose_date,
                            int(new_weeks),
                            hash_pw(new_pw),
                            float(new_height),
                            ", ".join(new_interests)
                        )
                        st.session_state["auth_user"] = new_id
                        st.toast("🎉 가입이 완료되었습니다!")
                        st.rerun()
    st.stop()

# 인증 완료 후 사용자 데이터 로드
user_id = st.session_state["auth_user"]
st.sidebar.success(f"👤 **{user_id}** 님 접속 중")

meal_records, ib_records, water_records, inj_records, cond_records = [], [], [], [], []
if meal_ws is not None:
    try:
        meal_records = [r for r in safe_get_records(meal_ws) if str(r.get("user_id")) == user_id]
    except Exception:
        pass
if inbody_ws is not None:
    try:
        ib_records = [r for r in safe_get_records(inbody_ws) if str(r.get("user_id")) == user_id and float(r.get("weight_kg", 0) or 0) > 0]
    except Exception:
        pass
if water_ws is not None:
    try:
        water_records = [r for r in safe_get_records(water_ws) if str(r.get("user_id")) == user_id]
    except Exception:
        pass
if injection_ws is not None:
    try:
        inj_records = [r for r in safe_get_records(injection_ws) if str(r.get("user_id")) == user_id]
    except Exception:
        pass
if condition_ws is not None:
    try:
        cond_records = [r for r in safe_get_records(condition_ws) if str(r.get("user_id")) == user_id]
    except Exception:
        pass

# 저장된 사용자 투약 및 신체 설정 로드
saved_dose_mg = 5.0
saved_dose_date = date.today()
saved_weeks_used = 4
saved_height_cm = 175.0
saved_interests = "근손실 방어 & 체지방 감량"

if settings_ws is not None:
    try:
        s_records = safe_get_records(settings_ws)
        user_s = [r for r in s_records if str(r.get("user_id")) == user_id]
        if user_s:
            saved_dose_mg = float(user_s[-1].get("dose_mg", 5.0))
            saved_weeks_used = int(user_s[-1].get("weeks_used", 4))
            if float(user_s[-1].get("height_cm", 0) or 0) > 0:
                saved_height_cm = float(user_s[-1].get("height_cm"))
            if str(user_s[-1].get("interests", "")).strip():
                saved_interests = str(user_s[-1].get("interests")).strip()
            d_str = str(user_s[-1].get("last_dose_date", ""))
            if len(d_str) >= 10:
                saved_dose_date = datetime.strptime(d_str[:10], "%Y-%m-%d").date()
    except Exception:
        pass

latest_weight = float(ib_records[-1]["weight_kg"]) if ib_records else 82.0
prev_muscle = float(ib_records[-1]["skeletal_muscle_kg"]) if (ib_records and float(ib_records[-1].get("skeletal_muscle_kg", 0)) > 0) else None
default_dose_idx = dose_options.index(saved_dose_mg) if saved_dose_mg in dose_options else 1

# [개선 1] 사이드바 내 정보·용량 수정 설정 버튼 (가입 시 잘못 입력한 키·용량 언제든 수정 가능)
with st.sidebar.expander("⚙️ 내 기본 정보 · 용량 수정", expanded=False):
    st.caption("가입 시 잘못 입력한 신장(cm)이나 초기 투약 정보를 수정할 수 있습니다.")
    edit_height = st.number_input("신장 (cm)", min_value=130.0, max_value=220.0, value=saved_height_cm, step=0.5)
    edit_dose = st.selectbox("기준 투약 용량 (mg)", dose_options, index=default_dose_idx)
    edit_dose_date = st.date_input("최근 주사일", value=saved_dose_date)
    edit_weeks = st.number_input("현재 용량 유지 주차", min_value=1, max_value=52, value=saved_weeks_used)
    
    parsed_saved_interests = [x.strip() for x in saved_interests.split(",") if x.strip() in interest_options]
    edit_interests = st.multiselect("관심사 수정", interest_options, default=parsed_saved_interests if parsed_saved_interests else ["💪 근손실 방어 & 체지방 감량"])
    
    if st.button("💾 수정사항 저장하기", type="primary", use_container_width=True):
        save_user_settings(
            settings_ws, user_id, edit_dose, edit_dose_date, int(edit_weeks),
            h_cm=float(edit_height), interests_str=", ".join(edit_interests)
        )
        st.toast("✅ 기본 정보 및 투약 설정이 수정되었습니다!")
        st.rerun()

if st.sidebar.button("로그아웃", use_container_width=True):
    st.session_state["auth_user"] = None
    st.rerun()

with st.sidebar.expander("🚨 회원 탈퇴 (데이터 영구 삭제)", expanded=False):
    st.caption("탈퇴 시 계정 정보와 모든 식단·인바디·투약·수분 기록이 즉시 영구 삭제되며 복구할 수 없습니다.")
    del_pw = st.text_input("비밀번호 재확인", type="password", key="del_pw_input")
    del_agree = st.checkbox("모든 기록이 영구 삭제됨에 동의합니다.", key="del_agree_chk")
    
    if st.button("회원 탈퇴 실행", type="secondary", use_container_width=True):
        if not del_pw:
            st.warning("비밀번호를 입력해 주세요.")
        elif not del_agree:
            st.warning("영구 삭제 동의란에 체크해 주세요.")
        else:
            s_records = safe_get_records(settings_ws)
            user_s = [r for r in s_records if str(r.get("user_id")) == user_id]
            stored_hash = str(user_s[-1].get("password_hash", "")).strip() if user_s else ""
            
            if stored_hash and stored_hash != hash_pw(del_pw):
                st.error("비밀번호가 일치하지 않습니다.")
            else:
                with st.spinner("계정 및 모든 누적 데이터를 삭제하는 중입니다..."):
                    delete_user_account(
                        [settings_ws, meal_ws, inbody_ws, water_ws, injection_ws, condition_ws],
                        user_id
                    )
                    clear_sheet_cache()
                    # 세션 상태 초기화 후 로그인 화면으로 복귀
                    for k in list(st.session_state.keys()):
                        del st.session_state[k]
                    st.toast("회원 탈퇴 및 모든 데이터 삭제가 완료되었습니다.")
                    st.rerun()

ADMIN_ID = "admin"  # 관리자 전용 닉네임 코드

if user_id == ADMIN_ID:
    with st.sidebar.expander("🛡️ 관리자 데이터 강제 정리", expanded=False):
        st.caption("관리자 전용: 특정 사용자 삭제 또는 닉네임 누락/오류 행 일괄 정리")
        
        # 1) 등록된 전체 사용자 목록 조회 및 특정 계정 강제 삭제
        all_users = sorted(list(set(
            str(r.get("user_id", "")).strip()
            for r in safe_get_records(settings_ws)
            if str(r.get("user_id", "")).strip()
        )))
        target_del_user = st.selectbox("강제 삭제할 닉네임 선택", ["(선택 안 함)"] + all_users, key="admin_del_user")
        if st.button("선택 계정 전체 데이터 강제 삭제", use_container_width=True):
            if target_del_user != "(선택 안 함)":
                delete_user_account(
                    [settings_ws, meal_ws, inbody_ws, water_ws, injection_ws, condition_ws],
                    target_del_user
                )
                st.toast(f"🗑️ [{target_del_user}] 계정의 모든 데이터가 강제 삭제되었습니다.")
                st.rerun()

        st.divider()

        # 2) user_id가 비어있거나 등록되지 않은 고아(이상) 데이터 일괄 삭제
        if st.button("🧹 닉네임 누락 · 미등록 이상 데이터 일괄 삭제", use_container_width=True):
            valid_users = set(all_users)
            for ws in [meal_ws, inbody_ws, water_ws, injection_ws, condition_ws]:
                if ws is None:
                    continue
                try:
                    rows = ws.get_all_values()
                    if len(rows) < 2:
                        continue
                    headers = [h.strip() for h in rows[0]]
                    if "user_id" not in headers:
                        continue
                    uid_col = headers.index("user_id")
                    bad_rows = [
                        idx for idx, r in enumerate(rows[1:], start=2)
                        if uid_col >= len(r) or str(r[uid_col]).strip() not in valid_users
                    ]
                    for r_idx in sorted(bad_rows, reverse=True):
                        ws.delete_rows(r_idx)
                except Exception as e:
                    st.error(f"정리 중 오류 ({ws.title}): {e}")
            st.toast("🧹 미등록/오류 데이터 행이 모두 정리되었습니다.")
            st.rerun()

# 현재 활성 상태 변수
current_weight = latest_weight
height_cm = saved_height_cm
dose_mg = saved_dose_mg
last_dose_date = saved_dose_date
weeks_used = saved_weeks_used

# 일일 권장 목표 계산
target_protein = round(current_weight * 1.5)
target_carbs = round(current_weight * 1.5)
target_fat = round(current_weight * 0.6)
target_water = int(round(current_weight * 30))

days_elapsed = max(0, (date.today() - last_dose_date).days)
active_mg, phase_title, phase_guide = calculate_active_level(dose_mg, days_elapsed, weeks_used)
current_week_label = get_week_label(date.today())

# --- 메인 내비게이션 3개 탭 ---
tab_today, tab_weekly, tab_monthly = st.tabs([
    "📸 오늘 기록 & 분석", "🗓️ 주별 상세 기록", "📅 월간 전체 모니터링"
])

# ==========================================
# TAB 1: 오늘 기록 & 분석 (주사 용량·시간·부위 + 영양 + 컨디션 + 사진 분석 통합)
# ==========================================
with tab_today:
    st.subheader(f"📊 투약 {days_elapsed}일 차 ({dose_mg}mg · {weeks_used}주차)")
    st.caption(f"현재 추정 체내 약물 잔존량: **{active_mg}mg** | 기준 주차: {current_week_label}")
    st.info(f"**{phase_title}**\n\n{phase_guide}")

    # [개선 2] 오늘 주사 맞음 + 용량·시간·부위 통합 입력 (클릭 시 전체 활성화 및 주기 자동 갱신)
    site_options = [
        "복부 좌측 (배꼽 왼쪽 5cm 이상)",
        "복부 우측 (배꼽 오른쪽 5cm 이상)",
        "허벅지 좌측 (앞·바깥쪽)",
        "허벅지 우측 (앞·바깥쪽)",
        "상완 좌측 (팔뚝 뒤쪽)",
        "상완 우측 (팔뚝 뒤쪽)"
    ]
    default_site_idx = 0
    last_inj_hint = ""
    if inj_records:
        last_inj = inj_records[-1]
        last_site = str(last_inj.get("site", ""))
        last_time = str(last_inj.get("injected_at", ""))
        if last_site in site_options:
            default_site_idx = (site_options.index(last_site) + 1) % len(site_options)
        last_inj_hint = f"직전 투여: {last_time} · {last_site} ({last_inj.get('dose_mg')}mg)"

    with st.expander("💉 오늘 주사 맞음 · 용량·시간·부위 기록하기", expanded=False):
        if last_inj_hint:
            st.caption(f"📌 {last_inj_hint} → 권장 로테이션: **{site_options[default_site_idx]}**")
        with st.form("today_injection_form"):
            ic1, ic2 = st.columns(2)
            with ic1:
                today_inj_dose = st.selectbox("투약 용량 (mg) · 증량/감량 선택", dose_options, index=default_dose_idx)
                today_inj_date = st.date_input("투약 날짜", value=date.today())
            with ic2:
                today_inj_time = st.time_input("투약 시간", value=datetime.now().time())
                today_inj_site = st.selectbox("주사 부위", site_options, index=default_site_idx)
                
            today_inj_memo = st.text_input("메모 (선택)", placeholder="예: 5mg 첫 증량 투약, 아침 공복")
            btn_inj_submit = st.form_submit_button("✅ 주사 맞음 저장 (주기·잔존량 전체 활성화)", type="primary", use_container_width=True)
            clear_sheet_cache()
            
            if btn_inj_submit:
                injected_at_str = f"{today_inj_date.strftime('%Y-%m-%d')} {today_inj_time.strftime('%H:%M')}"
                inj_week_label = get_week_label(today_inj_date)
                
                if injection_ws is not None:
                    try:
                        injection_ws.append_row([
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            user_id,
                            injected_at_str,
                            today_inj_dose,
                            today_inj_site,
                            today_inj_memo,
                            inj_week_label
                        ])
                    except Exception as e:
                        st.error(f"투약 기록 저장 중 오류: {e}")
                
                # 용량이 바뀌었으면 해당 용량 1주차로 자동 리셋, 동일 용량이면 유지 주차 누적
                if float(today_inj_dose) != float(saved_dose_mg):
                    new_weeks = 1
                else:
                    diff_days = (today_inj_date - saved_dose_date).days
                    new_weeks = (weeks_used + max(1, round(diff_days / 7))) if diff_days >= 5 else weeks_used
                    
                save_user_settings(settings_ws, user_id, float(today_inj_dose), today_inj_date, new_weeks)
                st.toast(f"💉 {today_inj_dose}mg ({injected_at_str}) 투약 반영 완료! 대시보드가 업데이트됩니다.")
                st.rerun()

    today_str = datetime.now().strftime("%Y-%m-%d")
    today_cal = sum(int(r.get("calories", 0)) for r in meal_records if str(r.get("timestamp", "")).startswith(today_str))
    today_pro = round(sum(float(r.get("protein_g", 0)) for r in meal_records if str(r.get("timestamp", "")).startswith(today_str)), 1)
    today_carb = round(sum(float(r.get("carbs_g", 0)) for r in meal_records if str(r.get("timestamp", "")).startswith(today_str)), 1)
    today_fat = round(sum(float(r.get("fat_g", 0)) for r in meal_records if str(r.get("timestamp", "")).startswith(today_str)), 1)
    today_water = sum(int(r.get("amount_ml", 0)) for r in water_records if str(r.get("timestamp", "")).startswith(today_str))

    # 1) 탄·단·지 & 칼로리 4열 지표 + 진행 바
    st.markdown("#### 🥗 오늘의 영양 섭취 현황")
    n1, n2, n3, n4 = st.columns(4)
    n1.metric("단백질 (목표)", f"{today_pro} / {target_protein}g", delta=f"잔여 {max(0, round(target_protein - today_pro, 1))}g", delta_color="off")
    n2.metric("탄수화물 (적정)", f"{today_carb} / {target_carbs}g", delta=f"잔여 {max(0, round(target_carbs - today_carb, 1))}g", delta_color="off")
    n3.metric("지방 (상한)", f"{today_fat} / {target_fat}g", delta=f"여유 {max(0, round(target_fat - today_fat, 1))}g", delta_color="off")
    n4.metric("누적 칼로리", f"{today_cal} kcal")

    p_col1, p_col2, p_col3 = st.columns(3)
    with p_col1:
        st.caption(f"단백질 달성률 ({min(100, int(today_pro / max(1, target_protein) * 100))}%)")
        st.progress(min(1.0, today_pro / max(1, target_protein)))
    with p_col2:
        st.caption(f"탄수화물 달성률 ({min(100, int(today_carb / max(1, target_carbs) * 100))}%)")
        st.progress(min(1.0, today_carb / max(1, target_carbs)))
    with p_col3:
        st.caption(f"지방 상한선 ({min(100, int(today_fat / max(1, target_fat) * 100))}%)")
        st.progress(min(1.0, today_fat / max(1, target_fat)))

    # 2) 수분 섭취 원클릭 트래커
    st.markdown("#### 💧 오늘의 수분 섭취 체크")
    w_col1, w_col2, w_col3 = st.columns([2, 1, 1])
    with w_col1:
        st.write(f"**현재 {today_water} ml** / 권장 {target_water} ml ({min(100, int(today_water / max(1, target_water) * 100))}%)")
        st.progress(min(1.0, today_water / max(1, target_water)))
    with w_col2:
        if st.button("🥤 +250ml (1컵)", use_container_width=True):
            if water_ws is not None:
                water_ws.append_row([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user_id, 250, current_week_label])
                clear_sheet_cache()
                st.rerun()
    with w_col3:
        if st.button("🧴 +500ml (1병)", use_container_width=True):
            if water_ws is not None:
                water_ws.append_row([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user_id, 500, current_week_label])
                clear_sheet_cache()
                st.rerun()

    st.divider()

    # 3) 컨디션 및 부작용 체크 (선택 시 자동 덮어쓰기 저장)
    today_cond = [r for r in cond_records if str(r.get("date")) == today_str]
    default_syms = [x.strip() for x in str(today_cond[-1].get("symptoms", "")).split(",") if x.strip()] if today_cond else ["없음 (컨디션 양호)"]

    def on_symptom_change():
        selected_syms = st.session_state.get("today_symptoms_select", ["없음 (컨디션 양호)"])
        upsert_daily_condition(condition_ws, user_id, dose_mg, days_elapsed, selected_syms, current_week_label)
        st.toast("🩺 오늘 컨디션이 자동 저장되었습니다.")

    st.subheader("🩺 오늘의 컨디션 & 부작용 체크 (선택 시 자동 저장)")
    symptoms = st.multiselect(
        "해당하는 증상을 선택하세요",
        ["없음 (컨디션 양호)", "울렁거림/메스꺼움", "속쓰림/위산 역류", "변비/복부 팽만", "피로감/어지럼증", "식욕 폭발(가짜 배고픔)"],
        default=default_syms,
        key="today_symptoms_select",
        on_change=on_symptom_change
    )

    st.divider()

    # 4) 식단 / 인바디 통합 사진 업로드
    st.subheader("📸 식단 또는 인바디 캡처 한 컷 올리기")
    uploaded_file = st.file_uploader("음식 사진이나 인바디 앱 결과 캡처 화면을 선택하세요 (AI가 자동 구분)", type=["jpg", "jpeg", "png"])

    portion_multiplier = st.radio(
        "섭취량 보정 (식단 사진일 때만 적용됩니다)",
        options=[0.5, 0.7, 1.0, 1.3],
        format_func=lambda x: f"절반 (0.5x)" if x == 0.5 else (f"적게 (0.7x)" if x == 0.7 else (f"1인분 (1.0x)" if x == 1.0 else "많이 (1.3x)")),
        index=2,
        horizontal=True
    )
    
if uploaded_file is not None:
        image = Image.open(uploaded_file)
        st.image(image, caption="업로드된 이미지", use_container_width=True)
        
        if st.button("🔍 AI 자동 판별 · 분석 및 기록 저장", type="primary", use_container_width=True):
            with st.spinner("이미지 유형을 판별하고 맞춤 데이터를 분석 중입니다..."):
                prev_muscle_info = f"{prev_muscle}kg" if prev_muscle else "이전 기록 없음"
                prompt = f"""
                당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 영양·체성분 코치입니다.
                의학적 처방이나 용량 변경 지시는 절대 하지 마세요.

                먼저 업로드된 이미지가 [음식/음료/영양제 사진]인지 [인바디(InBody) 앱 결과 캡처 또는 체성분 결과지]인지 정확히 판별하여 `image_type`에 'MEAL' 또는 'INBODY'를 반환하세요.

                [사용자 현재 상태]
                - 현재 체중: {current_weight}kg, 신장: {height_cm}cm (직전 골격근량: {prev_muscle_info}, 일일 목표: 단백질 {target_protein}g / 탄수화물 {target_carbs}g / 지방 상한 {target_fat}g)
                - 투약 용량: {dose_mg}mg (최근 투약 후 {days_elapsed}일 경과, 추정 체내 잔존량 {active_mg}mg)
                - 현재 주기 단계: {phase_title}
                - 오늘 호소하는 컨디션/부작용: {', '.join(symptoms)}
                - 사용자의 핵심 관리 관심사: {saved_interests} (코칭 피드백과 추천 솔루션 선정 시 이 관심사를 최우선으로 반영하세요)

                [분류별 분석 지침]
                1. image_type == 'MEAL' 인 경우:
                   - 사진 속 음식을 한국 표준 1인분 기준으로 분석한 뒤, 실제 섭취 비율({portion_multiplier}배)을 곱한 최종 칼로리·단백질·탄수화물·지방을 계산하세요.
                   - 현재 약물 주기, 부작용, 관심사에 맞춘 식단 피드백과 보충제/식단 카테고리를 제안하세요.
                2. image_type == 'INBODY' 인 경우:
                   - 화면에 표시된 체중(kg), 골격근량(kg), 체지방량(kg), 체지방률(%), BMI(kg/m2), 기초대사량(kcal) 숫자를 정확히 추출하세요.
                   - 만약 인바디 앱 설정상 '체지방량(kg)'만 표시되고 '체지방률(%)'이 안 보이면 `body_fat_pct`는 0.0으로, 반대로 '체지방률(%)'만 보이고 '체지방량(kg)'이 안 보이면 `body_fat_kg`는 0.0으로 반환하세요.
                   - BMI가 화면에 안 보이면 `bmi`는 0.0으로 반환하세요.
                   - 직전 골격근량({prev_muscle_info}) 및 현재 체중 대비 골격근량 유지 수준을 평가하고, 사용자 관심사에 맞춰 코칭하세요.
                """
                
                try:
                    response = client.models.generate_content(
                        model="gemini-3.8-flash",
                        contents=[image, prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=UnifiedAnalysisResult,
                            temperature=0.2,
                        ),
                    )
                except Exception as api_err:
                    st.error(f"Gemini API 호출 오류 상세: {api_err}")
                    st.stop()
                
                result = json.loads(response.text)
                img_type = result.get("image_type", "MEAL").upper()
                now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                
                if img_type == "INBODY":
                    w_kg = float(result.get("weight_kg", 0.0))
                    bf_kg = float(result.get("body_fat_kg", 0.0))
                    bf_pct = float(result.get("body_fat_pct", 0.0))
                    bmi_val = float(result.get("bmi", 0.0))
                    
                    if w_kg > 0:
                        if bf_kg > 0 and bf_pct <= 0:
                            result["body_fat_pct"] = round((bf_kg / w_kg) * 100, 1)
                        elif bf_pct > 0 and bf_kg <= 0:
                            result["body_fat_kg"] = round(w_kg * (bf_pct / 100), 1)
                        if bmi_val <= 0 and height_cm > 0:
                            result["bmi"] = round(w_kg / ((height_cm / 100) ** 2), 1)
                            
                    if inbody_ws is not None:
                        try:
                            inbody_ws.append_row([
                                now_ts, user_id, result["weight_kg"], result["skeletal_muscle_kg"],
                                result["body_fat_kg"], result["body_fat_pct"], result["bmr_kcal"],
                                result["coaching_feedback"], current_week_label, result["bmi"]
                            ])
                            clear_sheet_cache()
                        except Exception as e:
                            st.error(f"시트 저장 중 오류 발생: {e}")
                else:
                    if meal_ws is not None:
                        try:
                            meal_ws.append_row([
                                now_ts, user_id, current_weight, dose_mg, days_elapsed,
                                active_mg, ", ".join(symptoms), ", ".join(result["foods_detected"]),
                                result["calories"], result["protein_g"], result["carbs_g"],
                                result["fat_g"], result["gi_burden"], result["curation_category"],
                                current_week_label
                            ])
                            clear_sheet_cache()
                        except Exception as e:
                            st.error(f"시트 저장 중 오류 발생: {e}")
                
                st.session_state["last_analysis"] = result
                st.session_state["last_prev_muscle"] = prev_muscle
                clear_sheet_cache()
                st.rerun()
    
    # 5) 사진이 없을 때 텍스트 한 줄 입력 (사진 업로드 블록 아래로 이동)
    st.markdown("##### ✍️ 사진이 없을 땐 텍스트 한 줄로 바로 기록")
    with st.form("text_meal_form", clear_on_submit=True):
        tc1, tc2 = st.columns([3, 1])
        with tc1:
            meal_text_input = st.text_input(
                "먹은 음식과 양을 간단히 적어주세요",
                placeholder="예: 편의점 닭가슴살 1팩, 고단백 두유 190ml"
            )
        with tc2:
            btn_text_meal = st.form_submit_button("텍스트 분석·저장", use_container_width=True)
            
        if btn_text_meal and meal_text_input.strip():
            with st.spinner("입력한 식단의 영양소와 주기 맞춤 피드백을 분석 중입니다..."):
                text_prompt = f"""
                당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 영양 코치입니다.
                사용자가 텍스트로 입력한 식단: "{meal_text_input.strip()}"
                
                [사용자 현재 상태]
                - 현재 체중: {current_weight}kg, 일일 목표: 단백질 {target_protein}g / 탄수화물 {target_carbs}g / 지방 상한 {target_fat}g
                - 투약 용량: {dose_mg}mg (투약 후 {days_elapsed}일 경과, 추정 잔존량 {active_mg}mg), 현재 단계: {phase_title}
                - 오늘 호소하는 증상: {', '.join(symptoms)}
                - 주요 관심사: {saved_interests}
                
                `image_type`은 반드시 'MEAL'로 설정하고, 한국 표준 영양성분 기준으로 칼로리·단백질·탄수화물·지방·위장 부담도·맞춤 코칭 피드백을 반환하세요.
                """
                try:
                    t_res = client.models.generate_content(
                        model="gemini-3.8-flash",
                        contents=[text_prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=UnifiedAnalysisResult,
                            temperature=0.2,
                        ),
                    )
                    t_result = json.loads(t_res.text)
                    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    if meal_ws is not None:
                        meal_ws.append_row([
                            now_ts, user_id, current_weight, dose_mg, days_elapsed,
                            active_mg, ", ".join(symptoms), ", ".join(t_result["foods_detected"]),
                            t_result["calories"], t_result["protein_g"], t_result["carbs_g"],
                            t_result["fat_g"], t_result["gi_burden"], t_result["curation_category"],
                            current_week_label
                        ])
                        clear_sheet_cache()
                    st.session_state["last_analysis"] = t_result
                    st.rerun()
                except Exception as e:
                    st.error(f"텍스트 식단 분석 중 오류 발생: {e}")
    clear_sheet_cache()

    if uploaded_file is not None:
        image = Image.open(uploaded_file)
        st.image(image, caption="업로드된 이미지", use_container_width=True)
        
        if st.button("🔍 AI 자동 판별 · 분석 및 기록 저장", type="primary", use_container_width=True):
            with st.spinner("이미지 유형을 판별하고 맞춤 데이터를 분석 중입니다..."):
                prev_muscle_info = f"{prev_muscle}kg" if prev_muscle else "이전 기록 없음"
                prompt = f"""
                당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 영양·체성분 코치입니다.
                의학적 처방이나 용량 변경 지시는 절대 하지 마세요.

                먼저 업로드된 이미지가 [음식/음료/영양제 사진]인지 [인바디(InBody) 앱 결과 캡처 또는 체성분 결과지]인지 정확히 판별하여 `image_type`에 'MEAL' 또는 'INBODY'를 반환하세요.

                [사용자 현재 상태]
                - 현재 체중: {current_weight}kg, 신장: {height_cm}cm (직전 골격근량: {prev_muscle_info}, 일일 목표: 단백질 {target_protein}g / 탄수화물 {target_carbs}g / 지방 상한 {target_fat}g)
                - 투약 용량: {dose_mg}mg (최근 투약 후 {days_elapsed}일 경과, 추정 체내 잔존량 {active_mg}mg)
                - 현재 주기 단계: {phase_title}
                - 오늘 호소하는 컨디션/부작용: {', '.join(symptoms)}
                - 사용자의 핵심 관리 관심사: {saved_interests} (코칭 피드백과 추천 솔루션 선정 시 이 관심사를 최우선으로 반영하세요)

                [분류별 분석 지침]
                1. image_type == 'MEAL' 인 경우:
                   - 사진 속 음식을 한국 표준 1인분 기준으로 분석한 뒤, 실제 섭취 비율({portion_multiplier}배)을 곱한 최종 칼로리·단백질·탄수화물·지방을 계산하세요.
                   - 현재 약물 주기, 부작용, 관심사에 맞춘 식단 피드백과 보충제/식단 카테고리를 제안하세요.
                2. image_type == 'INBODY' 인 경우:
                   - 화면에 표시된 체중(kg), 골격근량(kg), 체지방량(kg), 체지방률(%), BMI(kg/m2), 기초대사량(kcal) 숫자를 정확히 추출하세요.
                   - 만약 인바디 앱 설정상 '체지방량(kg)'만 표시되고 '체지방률(%)'이 안 보이면 `body_fat_pct`는 0.0으로, 반대로 '체지방률(%)'만 보이고 '체지방량(kg)'이 안 보이면 `body_fat_kg`는 0.0으로 반환하세요.
                   - BMI가 화면에 안 보이면 `bmi`는 0.0으로 반환하세요.
                   - 직전 골격근량({prev_muscle_info}) 및 현재 체중 대비 골격근량 유지 수준을 평가하고, 사용자 관심사에 맞춰 코칭하세요.
                """
                
                try:
                    response = client.models.generate_content(
                        model="gemini-3.8-flash",
                        contents=[image, prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=UnifiedAnalysisResult,
                            temperature=0.2,
                        ),
                    )
                except Exception as api_err:
                    st.error(f"Gemini API 호출 오류 상세: {api_err}")
                    st.stop()
                
                result = json.loads(response.text)
                img_type = result.get("image_type", "MEAL").upper()
                now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                
                if img_type == "INBODY":
                    w_kg = float(result.get("weight_kg", 0.0))
                    bf_kg = float(result.get("body_fat_kg", 0.0))
                    bf_pct = float(result.get("body_fat_pct", 0.0))
                    bmi_val = float(result.get("bmi", 0.0))
                    
                    if w_kg > 0:
                        if bf_kg > 0 and bf_pct <= 0:
                            result["body_fat_pct"] = round((bf_kg / w_kg) * 100, 1)
                        elif bf_pct > 0 and bf_kg <= 0:
                            result["body_fat_kg"] = round(w_kg * (bf_pct / 100), 1)
                        if bmi_val <= 0 and height_cm > 0:
                            result["bmi"] = round(w_kg / ((height_cm / 100) ** 2), 1)
                            
                    if inbody_ws is not None:
                        try:
                            inbody_ws.append_row([
                                now_ts, user_id, result["weight_kg"], result["skeletal_muscle_kg"],
                                result["body_fat_kg"], result["body_fat_pct"], result["bmr_kcal"],
                                result["coaching_feedback"], current_week_label, result["bmi"]
                            ])
                        except Exception as e:
                            st.error(f"시트 저장 중 오류 발생: {e}")
                else:
                    if meal_ws is not None:
                        try:
                            meal_ws.append_row([
                                now_ts, user_id, current_weight, dose_mg, days_elapsed,
                                active_mg, ", ".join(symptoms), ", ".join(result["foods_detected"]),
                                result["calories"], result["protein_g"], result["carbs_g"],
                                result["fat_g"], result["gi_burden"], result["curation_category"],
                                current_week_label
                            ])
                        except Exception as e:
                            st.error(f"시트 저장 중 오류 발생: {e}")
                
                st.session_state["last_analysis"] = result
                st.session_state["last_prev_muscle"] = prev_muscle
                st.rerun()

    # 분석 결과 카드 출력
    if "last_analysis" in st.session_state:
        result = st.session_state["last_analysis"]
        saved_prev_muscle = st.session_state.get("last_prev_muscle")
        img_type = result.get("image_type", "MEAL").upper()
        
        st.divider()
        if img_type == "INBODY":
            st.success("📊 인바디(InBody) 결과 분석 및 상단 체중·목표 영양 자동 반영 완료!")
            i1, i2, i3, i4, i5 = st.columns(5)
            i1.metric("체중", f"{result['weight_kg']} kg")
            muscle_delta = f"{round(result['skeletal_muscle_kg'] - saved_prev_muscle, 1)} kg" if (saved_prev_muscle and result['skeletal_muscle_kg'] > 0) else None
            i2.metric("골격근량", f"{result['skeletal_muscle_kg']} kg", delta=muscle_delta)
            i3.metric("체지방량", f"{result['body_fat_kg']} kg")
            i4.metric("체지방률", f"{result['body_fat_pct']} %")
            i5.metric("BMI", f"{result.get('bmi', 0)}")
            st.warning(f"**💪 체성분 & 근손실 방어 코칭:** {result['coaching_feedback']}")
        else:
            st.success("🍽️ 식단 분석 및 상단 탄·단·지 누적 섭취량 자동 반영 완료!")
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("칼로리", f"{result['calories']} kcal")
            m2.metric("단백질", f"{result['protein_g']} g")
            m3.metric("탄수화물", f"{result['carbs_g']} g")
            m4.metric("지방", f"{result['fat_g']} g")
            st.write(f"**🍽️ 인식된 메뉴:** {', '.join(result['foods_detected'])} (위장 부담도: **{result['gi_burden']}**)")
            st.warning(f"**💡 주기 맞춤 코칭:** {result['coaching_feedback']}")
            
        cat_key = result.get("curation_category", "WPI_PROTEIN")
        item = CURATION_CATALOG.get(cat_key, CURATION_CATALOG["WPI_PROTEIN"])
        with st.container(border=True):
            st.markdown("#### 🎯 지금 상태에 딱 맞는 추천 솔루션")
            st.markdown(f"**{item['title']}**")
            st.write(f"추천 이유: {result['curation_reason']}")
            st.caption(item['desc'])
            st.link_button("👉 최저가·성분 확인하기 (제휴 링크)", item['link'])
            st.caption("※ 이 추천은 제휴 마케팅 활동의 일환으로, 구매 시 일정액의 수수료를 제공받을 수 있습니다.")

    st.divider()
    with st.expander("🗑️ 오입력 되돌리기 (내 최근 기록 1건 취소)", expanded=False):
        st.caption("실수로 중복 저장했거나 잘못 입력한 가장 최근 항목 1건을 즉시 삭제합니다.")
        
        def delete_last_user_row(ws, target_uid: str) -> bool:
            if ws is None:
                return False
            try:
                rows = ws.get_all_values()
                if len(rows) < 2:
                    return False
                headers = [h.strip() for h in rows[0]]
                if "user_id" not in headers:
                    return False
                uid_col = headers.index("user_id")
                for idx in range(len(rows), 1, -1):
                    r = rows[idx - 1]
                    if uid_col < len(r) and str(r[uid_col]).strip() == target_uid:
                        ws.delete_rows(idx)
                        clear_sheet_cache()
                        return True
                return False
            except Exception:
                return False

        uc1, uc2, uc3, uc4 = st.columns(4)
        with uc1:
            if st.button("🍽️ 최근 식단 1건 취소", use_container_width=True):
                if delete_last_user_row(meal_ws, user_id):
                    st.session_state.pop("last_analysis", None)
                    st.toast("최근 식단 기록 1건이 삭제되었습니다.")
                    st.rerun()
                else:
                    st.warning("삭제할 식단 기록이 없습니다.")
        with uc2:
            if st.button("💧 최근 수분 1건 취소", use_container_width=True):
                if delete_last_user_row(water_ws, user_id):
                    st.toast("최근 수분 기록 1건이 삭제되었습니다.")
                    st.rerun()
                else:
                    st.warning("삭제할 수분 기록이 없습니다.")
        with uc3:
            if st.button("📊 최근 인바디 1건 취소", use_container_width=True):
                if delete_last_user_row(inbody_ws, user_id):
                    st.session_state.pop("last_analysis", None)
                    st.toast("최근 인바디 기록 1건이 삭제되었습니다.")
                    st.rerun()
                else:
                    st.warning("삭제할 인바디 기록이 없습니다.")
        with uc4:
            if st.button("💉 최근 주사 1건 취소", use_container_width=True):
                if delete_last_user_row(injection_ws, user_id):
                    st.toast("최근 주사 기록 1건이 삭제되었습니다.")
                    st.rerun()
                else:
                    st.warning("삭제할 주사 기록이 없습니다.")

# ==========================================
# TAB 2: 주별 상세 기록 (입력 폼 제거 · 순수 조회 & AI 주간 진단 전용)
# ==========================================
with tab_weekly:
    st.subheader("🗓️ 주별 상세 기록")

    all_weeks = set([current_week_label])
    for r in meal_records + ib_records + water_records + inj_records + cond_records:
        wl = r.get("week_label")
        if wl:
            all_weeks.add(str(wl))
        elif r.get("timestamp"):
            try:
                dt_parsed = datetime.strptime(str(r["timestamp"])[:10], "%Y-%m-%d").date()
                all_weeks.add(get_week_label(dt_parsed))
            except Exception:
                pass
                
    sorted_weeks = sorted(list(all_weeks), reverse=True)
    selected_week = st.selectbox("조회할 주차를 선택하세요", sorted_weeks, index=0)

    def match_week(rec):
        if rec.get("week_label") == selected_week:
            return True
        if not rec.get("week_label") and rec.get("timestamp"):
            try:
                return get_week_label(datetime.strptime(str(rec["timestamp"])[:10], "%Y-%m-%d").date()) == selected_week
            except Exception:
                return False
        return False

    w_inj = [r for r in inj_records if match_week(r)]
    w_meals = [r for r in meal_records if match_week(r)]
    w_inbody = [r for r in ib_records if match_week(r)]
    w_water = [r for r in water_records if match_week(r)]
    w_cond = [r for r in cond_records if match_week(r)]

    wk_pro = round(sum(float(r.get("protein_g", 0)) for r in w_meals), 1)
    wk_carb = round(sum(float(r.get("carbs_g", 0)) for r in w_meals), 1)
    wk_fat = round(sum(float(r.get("fat_g", 0)) for r in w_meals), 1)
    wk_water_total = sum(int(r.get("amount_ml", 0)) for r in w_water)

    wc1, wc2, wc3, wc4 = st.columns(4)
    wc1.metric("주간 누적 단백질", f"{wk_pro} g")
    wc2.metric("주간 누적 탄수화물", f"{wk_carb} g")
    wc3.metric("주간 누적 지방", f"{wk_fat} g")
    wc4.metric("주간 누적 수분", f"{wk_water_total} ml")

    # 주간 AI 정밀 진단 리포트
    if st.button(f"🧠 {selected_week} AI 주간 정밀 진단 받기", key="btn_weekly_ai", use_container_width=True):
        with st.spinner(f"{selected_week} 데이터를 분석하여 맞춤 코칭 리포트를 생성 중입니다..."):
            weekly_payload = {
                "주차": selected_week,
                "주요_관심사": saved_interests,
                "일일_목표_단백질_g": target_protein,
                "일일_권장_수분_ml": target_water,
                "주간_누적_영양": {
                    "단백질_g": wk_pro,
                    "탄수화물_g": wk_carb,
                    "지방_g": wk_fat,
                    "수분_ml": wk_water_total,
                    "식단_기록_건수": len(w_meals)
                },
                "투약_기록": [
                    {"일시": r.get("injected_at"), "용량_mg": r.get("dose_mg"), "부위": r.get("site"), "메모": r.get("memo")}
                    for r in w_inj
                ],
                "일별_컨디션_부작용": [
                    {"날짜": r.get("date"), "투약경과일": r.get("days_elapsed"), "증상": r.get("symptoms")}
                    for r in w_cond
                ],
                "인바디_기록": [
                    {"일시": r.get("timestamp"), "체중_kg": r.get("weight_kg"), "골격근_kg": r.get("skeletal_muscle_kg"), "체지방률_pct": r.get("body_fat_pct")}
                    for r in w_inbody
                ],
                "식단_상세": [
                    {"일시": r.get("timestamp"), "음식": r.get("foods"), "칼로리": r.get("calories"), "단백질_g": r.get("protein_g"), "지방_g": r.get("fat_g"), "위장부담": r.get("gi_burden")}
                    for r in w_meals
                ]
            }
            st.session_state[f"weekly_report_{selected_week}"] = generate_period_ai_report(selected_week, weekly_payload)

    if f"weekly_report_{selected_week}" in st.session_state:
        with st.container(border=True):
            st.markdown(st.session_state[f"weekly_report_{selected_week}"])

    # [개선 3] 입력 폼 없이 해당 주차 투여 내역만 깔끔하게 표시
    st.markdown("##### 💉 해당 주차 투약 시간 · 부위 내역")
    if w_inj:
        df_w_inj = pd.DataFrame(w_inj)[["injected_at", "dose_mg", "site", "memo"]]
        df_w_inj.columns = ["투약일시", "용량(mg)", "주사부위", "메모"]
        st.dataframe(df_w_inj, use_container_width=True, hide_index=True)
    else:
        st.caption("선택한 주차에 기록된 주사 투약 내역이 없습니다. (오늘 기록 탭에서 기록할 수 있습니다)")

    st.markdown("##### 📊 해당 주차 인바디 기록")
    if w_inbody:
        df_w_ib = pd.DataFrame(w_inbody)
        for col in ["weight_kg", "skeletal_muscle_kg", "body_fat_kg", "body_fat_pct", "bmi"]:
            if col not in df_w_ib.columns:
                df_w_ib[col] = 0.0
            df_w_ib[col] = pd.to_numeric(df_w_ib[col], errors="coerce").fillna(0.0)
        mask_p = (df_w_ib["weight_kg"] > 0) & (df_w_ib["body_fat_kg"] > 0) & (df_w_ib["body_fat_pct"] <= 0)
        df_w_ib.loc[mask_p, "body_fat_pct"] = (df_w_ib.loc[mask_p, "body_fat_kg"] / df_w_ib.loc[mask_p, "weight_kg"] * 100).round(1)
        mask_b = (df_w_ib["weight_kg"] > 0) & (df_w_ib["bmi"] <= 0) & (height_cm > 0)
        df_w_ib.loc[mask_b, "bmi"] = (df_w_ib.loc[mask_b, "weight_kg"] / ((height_cm / 100) ** 2)).round(1)
        
        df_w_ib_show = df_w_ib[["timestamp", "weight_kg", "skeletal_muscle_kg", "body_fat_kg", "body_fat_pct", "bmi"]]
        df_w_ib_show.columns = ["측정일시", "체중(kg)", "골격근량(kg)", "체지방량(kg)", "체지방률(%)", "BMI"]
        st.dataframe(df_w_ib_show, use_container_width=True, hide_index=True)
    else:
        st.caption("선택한 주차에 기록된 인바디 데이터가 없습니다.")

    st.markdown("##### 🍽️ 해당 주차 식단 로그")
    if w_meals:
        df_w_meal = pd.DataFrame(w_meals)[["timestamp", "foods", "calories", "protein_g", "carbs_g", "fat_g", "gi_burden"]]
        df_w_meal.columns = ["기록일시", "음식", "칼로리", "단백질(g)", "탄수화물(g)", "지방(g)", "위장부담"]
        st.dataframe(df_w_meal, use_container_width=True, hide_index=True)
    else:
        st.caption("선택한 주차에 기록된 식단 데이터가 없습니다.")

# ==========================================
# TAB 3: 월간 전체 모니터링 대시보드
# ==========================================
with tab_monthly:
    st.subheader("📅 월간 전체 상태 모니터링")
    
    all_months = set([datetime.now().strftime("%Y-%m")])
    for r in meal_records + ib_records + water_records + cond_records:
        ts = str(r.get("timestamp", ""))
        if len(ts) >= 7:
            all_months.add(ts[:7])
            
    sorted_months = sorted(list(all_months), reverse=True)
    selected_month = st.selectbox("모니터링할 월을 선택하세요", sorted_months, index=0)

    m_meals = [r for r in meal_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_inbody = [r for r in ib_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_water = [r for r in water_records if str(r.get("timestamp", "")).startswith(selected_month)]
    m_cond = [r for r in cond_records if str(r.get("date", "")).startswith(selected_month)]

    # 월간 AI 종합 브리핑 리포트
    if st.button(f"🧠 {selected_month}월 AI 종합 분석 및 진료 브리핑 생성", key="btn_monthly_ai", use_container_width=True):
        with st.spinner(f"{selected_month}월 전체 기록을 종합 분석 중입니다..."):
            monthly_payload = {
                "대상월": selected_month,
                "주요_관심사": saved_interests,
                "일일_목표_단백질_g": target_protein,
                "일일_권장_수분_ml": target_water,
                "월간_인바디_추이": [
                    {"일시": r.get("timestamp"), "체중_kg": r.get("weight_kg"), "골격근_kg": r.get("skeletal_muscle_kg"), "체지방량_kg": r.get("body_fat_kg"), "체지방률_pct": r.get("body_fat_pct"), "BMI": r.get("bmi")}
                    for r in m_inbody
                ],
                "월간_컨디션_기록": [
                    {"날짜": r.get("date"), "투약경과일": r.get("days_elapsed"), "증상": r.get("symptoms")}
                    for r in m_cond
                ],
                "월간_식단_요약": {
                    "총_기록_끼니수": len(m_meals),
                    "누적_단백질_g": round(sum(float(r.get("protein_g", 0)) for r in m_meals), 1),
                    "누적_탄수화물_g": round(sum(float(r.get("carbs_g", 0)) for r in m_meals), 1),
                    "누적_지방_g": round(sum(float(r.get("fat_g", 0)) for r in m_meals), 1),
                    "고부담_식사_횟수": sum(1 for r in m_meals if r.get("gi_burden") == "높음")
                },
                "월간_수분_요약": {
                    "총_섭취량_ml": sum(int(r.get("amount_ml", 0)) for r in m_water),
                    "기록_횟수": len(m_water)
                }
            }
            st.session_state[f"monthly_report_{selected_month}"] = generate_period_ai_report(f"{selected_month}월", monthly_payload)

    if f"monthly_report_{selected_month}" in st.session_state:
        with st.container(border=True):
            st.markdown(st.session_state[f"monthly_report_{selected_month}"])

    # 1) 월간 체중 · 골격근량 · 체지방량 & 체지방률 · BMI 변화 추이
    st.markdown("#### 📉 월간 체중 · 골격근량 · 체지방 변화 추이")
    if m_inbody:
        df_ib = pd.DataFrame(m_inbody)
        df_ib["날짜"] = df_ib["timestamp"].str[:10]
        
        for col in ["weight_kg", "skeletal_muscle_kg", "body_fat_kg", "body_fat_pct", "bmi"]:
            if col not in df_ib.columns:
                df_ib[col] = 0.0
            df_ib[col] = pd.to_numeric(df_ib[col], errors="coerce").fillna(0.0)
            
        mask_pct = (df_ib["weight_kg"] > 0) & (df_ib["body_fat_kg"] > 0) & (df_ib["body_fat_pct"] <= 0)
        df_ib.loc[mask_pct, "body_fat_pct"] = (df_ib.loc[mask_pct, "body_fat_kg"] / df_ib.loc[mask_pct, "weight_kg"] * 100).round(1)
        
        mask_bmi = (df_ib["weight_kg"] > 0) & (df_ib["bmi"] <= 0) & (height_cm > 0)
        df_ib.loc[mask_bmi, "bmi"] = (df_ib.loc[mask_bmi, "weight_kg"] / ((height_cm / 100) ** 2)).round(1)
        
        df_ib_grouped = df_ib.groupby("날짜", as_index=False)[["weight_kg", "skeletal_muscle_kg", "body_fat_kg", "body_fat_pct", "bmi"]].last()
        
        first_w, last_w = df_ib_grouped["weight_kg"].iloc[0], df_ib_grouped["weight_kg"].iloc[-1]
        first_m, last_m = df_ib_grouped["skeletal_muscle_kg"].iloc[0], df_ib_grouped["skeletal_muscle_kg"].iloc[-1]
        first_pct, last_pct = df_ib_grouped["body_fat_pct"].iloc[0], df_ib_grouped["body_fat_pct"].iloc[-1]
        first_bmi, last_bmi = df_ib_grouped["bmi"].iloc[0], df_ib_grouped["bmi"].iloc[-1]
        
        mc1, mc2, mc3, mc4 = st.columns(4)
        mc1.metric("체중 변화", f"{last_w} kg", delta=f"{round(last_w - first_w, 1)} kg", delta_color="inverse")
        mc2.metric("골격근량 변화", f"{last_m} kg", delta=f"{round(last_m - first_m, 1)} kg")
        mc3.metric("체지방률 변화", f"{last_pct} %", delta=f"{round(last_pct - first_pct, 1)} %", delta_color="inverse")
        mc4.metric("BMI 변화", f"{last_bmi}", delta=f"{round(last_bmi - first_bmi, 1)}", delta_color="inverse")
        
        # 차트 1: 체중 -> 골격근량 -> 체지방량 순서 고정 (Y축 0부터 10 단위)
        order_kg = ["체중(kg)", "골격근량(kg)", "체지방량(kg)"]
        df_kg_melt = df_ib_grouped.rename(columns={
            "weight_kg": "체중(kg)",
            "skeletal_muscle_kg": "골격근량(kg)",
            "body_fat_kg": "체지방량(kg)"
        }).melt(id_vars=["날짜"], value_vars=order_kg, var_name="항목", value_name="수치(kg)")
        
        max_kg = max(90, int((df_kg_melt["수치(kg)"].max() // 10 + 1) * 10))
        chart_kg = alt.Chart(df_kg_melt).mark_line(point=True).encode(
            x=alt.X("날짜:N", title="측정일"),
            y=alt.Y(
                "수치(kg):Q",
                title="무게 (kg)",
                scale=alt.Scale(domain=[0, max_kg], nice=False),
                axis=alt.Axis(
                    values=list(range(0, max_kg + 1, 10)),
                    labelOverlap=False,
                    labelFlush=False,
                    labelPadding=4
                )
            ),
            color=alt.Color("항목:N", sort=order_kg, legend=alt.Legend(title="구분", orient="top")),
            tooltip=["날짜", "항목", "수치(kg)"]
        ).properties(height=320)
        st.altair_chart(chart_kg, use_container_width=True)
        
        # 차트 2: 체지방률(%) & BMI 추이 (Y축 0부터 5 단위)
        st.caption("📊 월간 체지방률(%) 및 BMI 변화 추이")
        order_idx = ["체지방률(%)", "BMI"]
        df_idx_melt = df_ib_grouped.rename(columns={
            "body_fat_pct": "체지방률(%)",
            "bmi": "BMI"
        }).melt(id_vars=["날짜"], value_vars=order_idx, var_name="항목", value_name="수치")
        
        max_idx = max(35, int((df_idx_melt["수치"].max() // 5 + 1) * 5))
        chart_idx = alt.Chart(df_idx_melt).mark_line(point=True).encode(
            x=alt.X("날짜:N", title="측정일"),
            y=alt.Y(
                "수치:Q",
                title="수치 (% / BMI)",
                scale=alt.Scale(domain=[0, max_idx], nice=False),
                axis=alt.Axis(
                    values=list(range(0, max_idx + 1, 5)),
                    labelOverlap=False,
                    labelFlush=False,
                    labelPadding=4
                )
            ),
            color=alt.Color("항목:N", sort=order_idx, legend=alt.Legend(title="지표", orient="top")),
            tooltip=["날짜", "항목", "수치"]
        ).properties(height=280)
        st.altair_chart(chart_idx, use_container_width=True)
    else:
        st.info(f"{selected_month}월에 기록된 인바디 데이터가 아직 없습니다.")

    st.divider()

    # 2) 월간 일별 탄·단·지 섭취 추이
    st.markdown("#### 🥗 월간 일별 탄·단·지 섭취량 추이")
    if m_meals:
        df_m = pd.DataFrame(m_meals)
        df_m["날짜"] = df_m["timestamp"].str[:10]
        df_m_daily = df_m.groupby("날짜", as_index=False)[["protein_g", "carbs_g", "fat_g", "calories"]].sum()
        
        avg_pro = round(df_m_daily["protein_g"].mean(), 1)
        avg_cal = int(df_m_daily["calories"].mean())
        st.caption(f"기록일({len(df_m_daily)}일) 기준 일평균 단백질 **{avg_pro}g** / 일평균 칼로리 **{avg_cal} kcal**")
        
        chart_macro = df_m_daily.set_index("날짜")[["protein_g", "carbs_g", "fat_g"]]
        chart_macro.columns = ["단백질(g)", "탄수화물(g)", "지방(g)"]
        st.bar_chart(chart_macro)
    else:
        st.info(f"{selected_month}월에 기록된 식단 데이터가 아직 없습니다.")

    st.divider()

    # 3) 월간 일별 수분 섭취 추이
    st.markdown("#### 💧 월간 일별 수분 섭취량(ml) 추이")
    if m_water:
        df_w = pd.DataFrame(m_water)
        df_w["날짜"] = df_w["timestamp"].str[:10]
        df_w_daily = df_w.groupby("날짜", as_index=False)["amount_ml"].sum()
        
        avg_water = int(df_w_daily["amount_ml"].mean())
        st.caption(f"기록일({len(df_w_daily)}일) 기준 일평균 수분 섭취량 **{avg_water} ml**")
        
        chart_water = df_w_daily.set_index("날짜")[["amount_ml"]]
        chart_water.columns = ["수분섭취(ml)"]
        st.bar_chart(chart_water)
    else:
        st.info(f"{selected_month}월에 기록된 수분 섭취 데이터가 아직 없습니다.")

    st.divider()

    # 4) 월간 주요 컨디션 & 부작용 발생 요약
    st.markdown("#### 🩺 월간 주요 컨디션 & 부작용 빈도")
    if m_cond:
        symptom_counts = {}
        for r in m_cond:
            raw_sym = str(r.get("symptoms", ""))
            for s in [x.strip() for x in raw_sym.split(",") if x.strip()]:
                if s != "없음 (컨디션 양호)":
                    symptom_counts[s] = symptom_counts.get(s, 0) + 1
        if symptom_counts:
            sym_summary = " | ".join([f"**{k}**: {v}회" for k, v in sorted(symptom_counts.items(), key=lambda x: x[1], reverse=True)])
            st.warning(f"📌 {selected_month}월 기록된 주요 부작용: {sym_summary}")
        else:
            st.success(f"✨ {selected_month}월에는 특이 부작용 없이 양호한 컨디션을 유지했습니다!")
    else:
        st.info(f"{selected_month}월에 기록된 컨디션 데이터가 아직 없습니다.")

# 하단 의료 면책 및 저작권 고지
st.divider()
st.caption(
    "⚠️ **면책 및 개인정보 안내:** 본 서비스(케어자로)는 식단, 수분, 체성분 및 투약 일정을 돕는 자가 관리 보조 도구이며, "
    "의학적 진단·처방이나 전문의약품의 투약 용량 결정을 대신하지 않습니다. 투약 및 부작용 관련 사항은 반드시 담당 의사와 상의하세요. "
    "개인정보 보호를 위해 실명이나 연락처 대신 임의의 닉네임 코드를 사용해 주세요.\n\n"
    "© 2026 Carejaro. All rights reserved."
)
