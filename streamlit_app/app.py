import os
import sys
import time
import re
import secrets
import base64
import importlib
from contextlib import nullcontext
from html import escape
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from pathlib import Path

# Streamlit Cloud launches this file from ``streamlit_app/``. Add the
# repository root explicitly so sibling application packages such as ``api``
# resolve identically in local and hosted environments.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from streamlit_app.answer_emphasis import emphasis_html
from streamlit_app.answer_recovery import collect_answer, recover_answer
from streamlit_app.conversation_identity import parse_self_introduction, role_acknowledgement
from streamlit_app.question_context import question_context_html
subject_choice_ui = importlib.import_module("streamlit_app.subject_choice")
if getattr(subject_choice_ui, "SUBJECT_CHOICE_VERSION", 0) < 4:
    subject_choice_ui = importlib.reload(subject_choice_ui)
recognised_subject = subject_choice_ui.recognised_subject
render_subject_choice = subject_choice_ui.render_subject_choice
abbreviation_module = importlib.import_module("api.abbreviation_clarification")
from api.topic_meaning import resolve_term, view_request
from api.meaning_resolution import inspect_query
if not hasattr(abbreviation_module, "SENSES"):
    abbreviation_module = importlib.reload(abbreviation_module)
abbreviation_clarification = abbreviation_module.abbreviation_clarification
clarification_ui = importlib.import_module("streamlit_app.clarification_choices")
if getattr(clarification_ui, "CLARIFICATION_CHOICES_VERSION", 0) < 2:
    clarification_ui = importlib.reload(clarification_ui)
render_clarification_choices = clarification_ui.render_clarification_choices
from streamlit_app.learning_trail import render_learning_trail, render_trail_rows, continuation_prompt
from streamlit_app.google_signin import require_google_account, sign_out, local_developer_enabled
user_profile_menu = importlib.import_module("streamlit_app.user_profile_menu")
if getattr(user_profile_menu, "PROFILE_MENU_VERSION", 0) < 4:
    user_profile_menu = importlib.reload(user_profile_menu)
render_user_profile_menu = user_profile_menu.render_user_profile_menu
from streamlit_app.page_branding import tab_icon
from streamlit_app.account_settings import show_account_settings

import requests
import streamlit as st
from streamlit_app.initial_answer_format import answer_markdown, guided_questions, visible_profile
from streamlit_app.conceptual_lineage import render_lineage
import streamlit.components.v1 as components
import streamlit_app.learning_flow as learning_flow
import streamlit_app.qc_ui as qc_ui
from streamlit_app.qc_scroll_follow import focus_qc_query
local_tools = None
if local_developer_enabled() and os.getenv("INI_OWNER_TRIAL") == "1" and importlib.util.find_spec("streamlit_app.owner_clock"):
    from streamlit_app import owner_clock as local_tools
    render_sidebar_clock = local_tools.render_sidebar_clock
else:
    from streamlit_app.sidebar_clock import render_sidebar_clock

# Streamlit Cloud can rerun this entry point in a process that still has an
# older helper module cached. Reload before binding newly added helpers so a
# deployment cannot fail with a stale-module ImportError.
if not hasattr(learning_flow, "resolve_generation_status"):
    learning_flow = importlib.reload(learning_flow)
# The same hot-deploy behavior can leave the first QC module version in
# sys.modules. That version takes four arguments in maybe_start_qc, while
# this entry point passes the chat-attachment callback as a fifth argument.
if (
    not hasattr(qc_ui, "process_pending_qc")
    or getattr(qc_ui, "QC_UI_VERSION", 0) < 3
):
    qc_ui = importlib.reload(qc_ui)
continuation_context = learning_flow.continuation_context
resolve_generation_status = learning_flow.resolve_generation_status
resolve_learning_submission = learning_flow.resolve_learning_submission
from storage_sqlite import (
    init_db,
    save_session,
    list_sessions,
    load_session,
    delete_session,
    rename_session,
)
from time_utils import browser_local_now
from topic_profile import (
    extract_continue_journey,
    extract_core_explanation,
    extract_learning_paths,
    extract_learning_loop,
    extract_topic_profile,
    extract_your_question,
    split_intro_major_areas,
    split_prerequisite_items,
    split_prerequisites,
)
import response_profile

if getattr(response_profile, "RESPONSE_PROFILE_VERSION", 0) < 8:
    response_profile = importlib.reload(response_profile)
build_response_profile = response_profile.build_response_profile
import api.response_accuracy as response_accuracy

if getattr(response_accuracy, "ACCURACY_CONTRACT_VERSION", 0) < 3:
    response_accuracy = importlib.reload(response_accuracy)
import streamlit_app.knowledge_map as knowledge_map

if getattr(knowledge_map, "KNOWLEDGE_MAP_VERSION", 0) < 13:
    knowledge_map = importlib.reload(knowledge_map)
compact_knowledge_map_projection = knowledge_map.compact_knowledge_map_projection
expanded_knowledge_map_entry = knowledge_map.expanded_knowledge_map_entry
from structured_validation import validate_structured_learning_answer
from streamlit_app.subject_metadata import normalize_topic_profile
from api.response_accuracy import normalize_response_accuracy
# Product knowledge was introduced after the original Streamlit entry point.
# Keep startup resilient while a deployment rolls between revisions: an older
# checkout must still render instead of failing before the first frame.
try:
    import api.product_knowledge as product_knowledge

    # Streamlit can rerun the entry script without refreshing already-imported
    # helper modules after a deployment sync. Force a reload when the running
    # module predates the routing repair so hosted sessions cannot retain the
    # old product-query detector.
    if getattr(product_knowledge, "PRODUCT_KNOWLEDGE_VERSION", 0) < 9:
        product_knowledge = importlib.reload(product_knowledge)
    answer_ini_product_query = product_knowledge.answer_ini_product_query
except ModuleNotFoundError as exc:
    if exc.name != "api.product_knowledge":
        raise

    def answer_ini_product_query(
        text: str,
        user_profile: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        return None

try:
    import api.context_resolution as context_resolution

    if getattr(context_resolution, "CONTEXT_RESOLUTION_VERSION", 0) < 2:
        context_resolution = importlib.reload(context_resolution)
    find_contextual_topic_match = context_resolution.find_contextual_topic_match
    resolve_learning_followup = context_resolution.resolve_learning_followup
    should_continue_practical_context = (
        context_resolution.should_continue_practical_context
    )
except (ModuleNotFoundError, ImportError) as exc:
    # Streamlit Cloud can briefly run the new entry point while an older
    # dependency module is still loaded during a rolling deployment. Missing
    # optional context helpers must degrade safely instead of blanking the app.
    if isinstance(exc, ModuleNotFoundError) and exc.name != "api.context_resolution":
        raise

    def find_contextual_topic_match(
        query: str,
        candidates: Iterable[str],
    ) -> Optional[Dict[str, object]]:
        return None

    def should_continue_practical_context(
        query: str,
        **_: Any,
    ) -> bool:
        return False

    def resolve_learning_followup(query: str, active_topic: str) -> str:
        return query

from api.interrogate import extract_topic as extract_learning_topic
import api.capability_boundary as capability_boundary

if getattr(capability_boundary, "CAPABILITY_BOUNDARY_VERSION", 0) < 3:
    capability_boundary = importlib.reload(capability_boundary)
assess_capability = capability_boundary.assess_capability
import api.conversation_interpreter as conversation_interpreter
conversation_engine = importlib.import_module("api.conversation_engine")
if not hasattr(conversation_engine, "conversational_followup"):
    conversation_engine = importlib.reload(conversation_engine)
conversational_followup = conversation_engine.conversational_followup

if (
    not hasattr(conversation_interpreter, "should_preserve_conversation_context")
    or getattr(conversation_interpreter, "CONVERSATION_INTERPRETER_VERSION", 0) < 15
):
    conversation_interpreter = importlib.reload(conversation_interpreter)
interpret_turn = conversation_interpreter.interpret_turn
is_self_contained_request = conversation_interpreter.is_self_contained_request
should_preserve_conversation_context = (
    conversation_interpreter.should_preserve_conversation_context
)
ensure_honest_ai_voice = conversation_interpreter.ensure_honest_ai_voice
import api.intent_layer as intent_layer

if getattr(intent_layer, "INTENT_LAYER_VERSION", 0) < 8:
    intent_layer = importlib.reload(intent_layer)
detect_intent = intent_layer.detect_intent
import api.response_strategy as response_strategy

if (
    getattr(response_strategy, "RESPONSE_STRATEGY_VERSION", 0) < 9
    or not hasattr(response_strategy, "contextualize_learning_question")
    or not hasattr(response_strategy, "knowledge_structure_map_for_action")
):
    response_strategy = importlib.reload(response_strategy)
KS_EXPLICIT = response_strategy.KS_EXPLICIT
KS_RECOMMENDED = response_strategy.KS_RECOMMENDED
assess_ks_suitability = response_strategy.assess_ks_suitability
extract_knowledge_structure_topic = response_strategy.extract_knowledge_structure_topic
fallback_learning_questions = response_strategy.fallback_learning_questions
contextualize_learning_question = response_strategy.contextualize_learning_question
is_explicit_knowledge_structure_request = (
    response_strategy.is_explicit_knowledge_structure_request
)
question_intelligence_limit = response_strategy.question_intelligence_limit
select_lightweight_questions = response_strategy.select_lightweight_questions
initial_answer_opening = response_strategy.initial_answer_opening
related_questions_bridge = response_strategy.related_questions_bridge
knowledge_structure_bridge = response_strategy.knowledge_structure_bridge
knowledge_structure_action = response_strategy.knowledge_structure_action
knowledge_structure_map_for_action = response_strategy.knowledge_structure_map_for_action
no_knowledge_structure_notice = response_strategy.no_knowledge_structure_notice
import api.question_map_focus as question_map_focus

# Streamlit can retain an older imported helper during a development hot
# reload. Refresh when the matcher contract or scoring version has changed;
# normal app reruns and production startup do not reload the module.
if (
    not hasattr(question_map_focus, "find_direct_answer_matches")
    or getattr(question_map_focus, "FOCUS_MATCHER_VERSION", 0) < 8
):
    question_map_focus = importlib.reload(question_map_focus)
find_direct_answer_matches = question_map_focus.find_direct_answer_matches
FOCUS_MATCHER_VERSION = question_map_focus.FOCUS_MATCHER_VERSION
from fce_content import FCE_MESSAGES, FCE_QUOTES, FCE_TOPIC_EXAMPLES
fce_component = importlib.import_module("fce_component")
if getattr(fce_component, "FCE_COMPONENT_VERSION", 0) < 5:
    fce_component = importlib.reload(fce_component)
render_fce = fce_component.render_fce
splash_component = importlib.import_module("splash_component")
if getattr(splash_component, "SPLASH_COMPONENT_VERSION", 0) < 2:
    splash_component = importlib.reload(splash_component)
render_app_splash = splash_component.render_app_splash
from landing_guidance import render_landing_guidance
import new_chat_update_component

# Streamlit Cloud may rerun this entry point without clearing imported helper
# modules after a deploy. Reload an older release-notice helper before binding
# its callable so a changed function signature cannot crash New Chat.
if getattr(new_chat_update_component, "NEW_CHAT_UPDATE_COMPONENT_VERSION", 0) < 26:
    new_chat_update_component = importlib.reload(new_chat_update_component)
render_new_chat_update = new_chat_update_component.render_new_chat_update



# =========================
# Config
# =========================
DEFAULT_API_BASE = os.environ.get("INI_API_BASE", "http://127.0.0.1:8000")
DEV_MODE = os.environ.get("INI_DEV_MODE", "0") == "1"
MNL_AVAILABLE = False
PDF_TRIAL = (local_developer_enabled() and os.getenv("INI_OWNER_TRIAL") == "1"
             and importlib.util.find_spec("streamlit_app.document_learning") is not None)
if PDF_TRIAL:
    from streamlit_app import document_learning as pdf_learning

NEW_CHAT_UPDATE_VERSION = "v0.1.8"
NEW_CHAT_UPDATE_RELEASE_DATE = date(2026, 10, 31)
NEW_CHAT_UPDATE_WINDOW_DAYS = 7


def _new_chat_update_window_active(today: Optional[date] = None) -> bool:
    """Keep each release notice available for one week from its release date."""
    current_day = today or datetime.now(ZoneInfo("America/New_York")).date()
    expires_on = NEW_CHAT_UPDATE_RELEASE_DATE + timedelta(
        days=NEW_CHAT_UPDATE_WINDOW_DAYS
    )
    return NEW_CHAT_UPDATE_RELEASE_DATE <= current_day < expires_on


# =========================
# Page Setup
# =========================
st.set_page_config(page_title="InI.ai", page_icon=tab_icon(), layout="wide", initial_sidebar_state="expanded")

from streamlit_app.privacy_page import show_public_privacy_page
if show_public_privacy_page():
    st.stop()

google_signin_enabled = os.environ.get("INI_GOOGLE_SIGNIN_ENABLED") == "1"
if google_signin_enabled:
    visitor_id = require_google_account()
else:
    # Restore the existing public visitor workflow while account login is unfinished.
    visitor_param = st.query_params.get("visitor")
    if isinstance(visitor_param, list):
        visitor_param = visitor_param[-1] if visitor_param else ""
    visitor_id = str(visitor_param or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", visitor_id):
        visitor_id = secrets.token_urlsafe(24)
        st.query_params["visitor"] = visitor_id
    st.session_state.visitor_id = visitor_id

CSS = """
<style>
:root{
  --muted:#6b7280;
  --card:#ffffff;
  --stroke:#e5e7eb;
  --soft:#f8fafc;
  --ink:#0f172a;

  --bubbleUser:#eef2ff;
  --bubbleAsst:#ffffff;

  --litOver:#e0e7ff;
  --litQuiz:#ede9fe;
}

/* Material icons removed to prevent stray keyboard_double_arrow_right text rendering */

html, body{
  font-family: "Aptos", "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif !important;
  color: var(--ink);
}
button, input, textarea, select, label, p, div, a{
  font-family: "Aptos", "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif !important;
}

span{
  font-family: inherit;
}

/*
 * Script-only st.iframe bridges are rendered at one pixel high. Streamlit can
 * expose that pixel as a stray horizontal speck near the first query. Keep the
 * scripts active while removing their invisible host frames from page layout.
 */
[data-testid="stElementContainer"]:has(iframe[data-testid="stIFrame"][title="st.iframe"]){
  position: absolute !important;
  width: 0 !important;
  height: 0 !important;
  min-height: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  overflow: visible !important;
  pointer-events: none !important;
}

iframe[data-testid="stIFrame"][title="st.iframe"]{
  position: absolute !important;
  width: 0 !important;
  height: 0 !important;
  min-height: 0 !important;
  border: 0 !important;
  opacity: 0 !important;
  pointer-events: none !important;
}

/* Sidebar collapse icon: replace broken ligature text with a clean arrow */
[data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"]{
  font-size: 0 !important;
  line-height: 1 !important;
  color: transparent !important;
  position: relative !important;
  display: inline-block !important;
  width: 1.5rem !important;
  height: 1.5rem !important;
}

[data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"]::before{
  content: "❮" !important;
  font-size: 1.15rem !important;
  line-height: 1.5rem !important;
  color: rgba(49, 51, 63, 0.6) !important;
  position: absolute !important;
  inset: 0 !important;
  text-align: center !important;
}

[data-testid="stSidebarCollapseButton"]{
  min-width: 2rem !important;
  min-height: 2rem !important;
}

.main .block-container{
  max-width: 980px;
  padding-top: 1.25rem;
  padding-bottom: 2.5rem;
}

/* --- Sidebar clock tile --- */
.clock_tile{
  width: 100%;
  border: 1px solid rgba(148, 163, 184, 0.20);
  border-radius: 12px;
  background: var(--card);
  padding: 14px 12px 11px;
  margin: 6px 0 12px 0;
  box-shadow:
    0 10px 26px rgba(15, 23, 42, 0.055),
    0 2px 7px rgba(15, 23, 42, 0.035);
}
.clock_center{
  display:grid;
  grid-template-columns:minmax(0, 1fr) auto;
  align-items:center;
  gap: 9px;
}
.clock_date_group,
.clock_time_group{display:flex; align-items:center; gap:7px; min-width:0;}
.clock_date_group{overflow:visible;}
.clock_time_group{padding-left:10px; border-left:1px solid rgba(148,163,184,.30);}
.clock_calendar_icon,
.clock_face_icon{width:25px; height:25px; color:#111827; flex:0 0 auto;}
.clock_date_stack{display:flex; flex-direction:column; min-width:0; line-height:1.05;}
.clock_day{font-size:9px; font-weight:520; color:#667085; white-space:nowrap;}
.clock_date{font-size:10px; font-weight:550; color:#344054; white-space:nowrap; letter-spacing:-.08px;}
.clock_time{
  font-size: 17px;
  font-weight: 560;
  line-height: 1;
  letter-spacing: 0.5px;
}
.clock_ampm{
  font-size: 9px;
  font-weight: 520;
  color: var(--muted);
  margin-top: 5px;
}
.clock_row_bottom{
  display:flex;
  gap: 8px;
  margin-top: 10px;
}
.clock_box{
  flex:1;
  border: 1px solid var(--stroke);
  border-radius: 10px;
  background: var(--soft);
  padding: 6px 8px;
  text-align:center;
  font-size: 13px;
  font-weight: 650;
  color: var(--ink);
}

.badge{
  display:flex;
  align-items:center;
  gap:10px;
  width:100%;
  min-height:34px;
  padding: 7px 12px;
  border-radius:9px;
  font-size:12px;
  font-weight:500;
  color:#475467;
  border:1px solid rgba(148, 163, 184, 0.25);
  background:rgba(255,255,255,.76);
  box-shadow:none;
}
.badge::before{content:""; width:7px; height:7px; border-radius:50%; background:#f51b3f; box-shadow:0 0 0 3px rgba(245,27,63,.08);}
.clock_tile .badge{
  min-height:0;
  margin-top:12px;
  padding:10px 2px 1px;
  border:0;
  border-top:1px solid rgba(148,163,184,.24);
  border-radius:0;
  background:transparent;
  font-size:11px;
}
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new{
  width:fit-content !important;
  margin:-4px 0 5px !important;
}
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new div.stButton > button[kind="tertiary"]{
  width:auto !important;
  min-height:0 !important;
  height:auto !important;
  justify-content:flex-start !important;
  margin:0 !important;
  padding:3px 2px !important;
  border:0 !important;
  border-radius:0 !important;
  background:transparent !important;
  box-shadow:none !important;
  color:#667085 !important;
  text-align:left !important;
}
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new div.stButton > button[kind="tertiary"]::before{
  width:5px;
  height:5px;
  margin-right:6px;
  border-radius:50%;
  background:#f51b3f;
  box-shadow:0 0 0 3px rgba(245,27,63,.07);
  content:"";
}
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new button p{
  margin:0 !important;
  font-size:10px !important;
  font-weight:560 !important;
  line-height:1.25 !important;
}
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new button:hover,
[data-testid="stSidebar"] .st-key-ini_sidebar_whats_new button:focus-visible{
  border:0 !important;
  background:transparent !important;
  box-shadow:none !important;
  color:#f51b3f !important;
}
.small{ font-size: 12px; }
.bigtitle{ font-size: 30px; font-weight: 750; margin: 0 0 12px 0; }

div[data-testid="stSidebar"] .block-container{
  padding-top: 8px;
  padding-bottom: 148px;
}

.ini-sidebar-logo{display:flex; align-items:center; justify-content:center; margin:-38px 0 10px; padding:0;}
.ini-sidebar-section{color:var(--muted); font-size:11px; font-weight:560; letter-spacing:.01em; margin:14px 0 5px;}
.ini-chat-section-title{font-size:11px; font-weight:560; margin-top:3px; margin-bottom:4px;}
.ini-chat-divider{height:1px; background:rgba(148,163,184,.42); margin:8px 0 1px;}
.ini-sidebar-session-list{
  max-height:none;
  overflow-y:visible !important;
  overflow-x:clip;
  padding-right:3px;
}
.ini-sidebar-more > summary{
  display:block;
  padding:7px 2px 5px;
  color:#475467;
  font-size:11px;
  font-weight:560;
  cursor:pointer;
  list-style:none;
}
.ini-sidebar-more > summary::-webkit-details-marker{display:none;}
.ini-sidebar-more > summary::before{content:"See more";}
.ini-sidebar-more[open] > summary{display:none;}
.ini-sidebar-more:not([open]) > .ini-sidebar-more__rows{display:none;}
.ini-sidebar-more[open] > .ini-sidebar-more__rows{display:block;}
.ini-sidebar-empty{display:flex; align-items:center; gap:10px; padding:10px 2px 4px; color:var(--muted);}
.ini-sidebar-empty-icon{font-size:21px; color:#f51b3f; line-height:1;}
.ini-sidebar-empty-title{font-size:13px; font-weight:570; color:var(--ink);}
.ini-sidebar-empty-copy{font-size:11px; margin-top:2px; line-height:1.35;}
.ini-sidebar-footer, .st-key-account_profile_footer{
  position:fixed;
  left:18px;
  bottom:2px;
  z-index:20;
  width:252px;
  padding-top:9px;
  border-top:1px solid rgba(148,163,184,.42);
  background:#f5f6f8;
}
.ini-sidebar-profile{
  position:relative;
}
.ini-sidebar-profile > summary{
  display:flex;
  align-items:center;
  gap:10px;
  min-height:38px;
  padding:6px 7px;
  border-radius:8px;
  color:#111827;
  font-size:12px;
  font-weight:520;
  cursor:pointer;
  list-style:none;
}
.ini-sidebar-profile > summary::-webkit-details-marker{display:none;}
.ini-sidebar-profile__menu{
  position:absolute;
  left:0;
  right:0;
  bottom:46px;
  padding:6px;
  border:1px solid rgba(148,163,184,.28);
  border-radius:10px;
  background:#fff;
  box-shadow:0 12px 28px rgba(15,23,42,.12);
}
.ini-sidebar-profile__menu-item{
  display:flex;
  align-items:center;
  gap:9px;
  min-height:36px;
  padding:6px 8px;
  border-radius:7px;
  color:#111827;
  font-size:12px;
  font-weight:520;
}
.ini-sidebar-profile__menu-item:hover{background:rgba(100,116,139,.07);}
.ini-sidebar-profile__menu-icon{width:18px; height:18px; flex:0 0 18px;}
.ini-sidebar-footer__avatar{
  display:grid;
  place-items:center;
  width:22px;
  height:22px;
  flex:0 0 22px;
  border-radius:50%;
  background:#111827;
  color:#fff;
  font-size:10px;
  font-weight:650;
}

/* Keep the navigation rail binary: collapsed or one stable open width.
   Streamlit otherwise exposes an 8px drag handle and arbitrary widths. */
[data-testid="stSidebar"] div[style*="cursor: col-resize"] {
  display: none !important;
  pointer-events: none !important;
}
@media (min-width: 721px) {
  [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"]) {
    width: 288px !important;
    min-width: 288px !important;
    max-width: 288px !important;
  }
  [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"]) .block-container {
    width: 100% !important;
    max-width: 100% !important;
  }
}

/* Sidebar navigation: clean text rows without button/card chrome. */
.ini-sidebar-nav{
  display:flex;
  flex-direction:column;
  gap:4px;
  margin-top:9px;
}
.ini-sidebar-nav-card{
  display:flex;
  align-items:center;
  gap:12px;
  min-height:42px;
  padding:9px 8px;
  border:0;
  border-radius:8px;
  background:transparent;
  color:var(--ink) !important;
  font-size:14.5px;
  font-weight:540;
  line-height:1.25;
  text-decoration:none !important;
  box-shadow:none;
  transition:background 160ms ease, color 160ms ease;
}
.ini-sidebar-nav-copy{
  display:flex;
  min-width:0;
  flex-direction:column;
  align-items:flex-start;
  gap:2px;
}
.ini-sidebar-nav-title{
  display:block;
  line-height:1.2;
}
.ini-sidebar-nav-status{
  display:block;
  color:#7b8490;
  font-size:10.5px;
  font-weight:450;
  line-height:1.15;
}
.ini-sidebar-nav-icon{
  width:27px;
  height:27px;
  flex:0 0 27px;
  color:#111827;
  stroke-linecap:round;
  stroke-linejoin:round;
}
.ini-sidebar-nav-card.is-active .ini-sidebar-nav-icon{
  color:#f51b3f;
}
.ini-sidebar-nav-card:hover{
  background:rgba(100,116,139,.07);
  text-decoration:none !important;
}
.ini-sidebar-nav-card.is-active{
  background:rgba(148,163,184,.075);
  box-shadow:none;
  font-weight:570;
}

/* Prevent Continue wrapping */
button[kind="secondary"]{
  min-width: 110px !important;
}

/* =========================
   UIB capsule (stable)
   ========================= */
.ini_uib_wrap{ margin-top: 120px; }
.ini_uib_outer{
  display:flex;
  justify-content:center;
  width:100%;
}
.ini_uib_capsule{
  width: min(980px, 100%);
  border: 1px solid var(--stroke);
  background: #fff;
  border-radius: 999px;
  padding: 14px 18px;
}
.ini_uib_capsule [data-testid="stHorizontalBlock"]{
  flex-wrap: nowrap !important;
  align-items:center !important;
}
.ini_uib_capsule [data-testid="column"]{
  min-width: 0 !important;
}
.ini_uib_capsule div[data-testid="stTextInput"] input{
  border-radius: 999px !important;
  padding-top: 10px !important;
  padding-bottom: 10px !important;
}
.ini_uib_capsule [data-testid="column"]:nth-child(2) button,
.ini_uib_capsule [data-testid="column"]:nth-child(3) button,
.ini_uib_capsule [data-testid="column"]:nth-child(4) button{
  border-radius: 999px !important;
  width: 40px !important;
  height: 40px !important;
  padding: 0 !important;
  border: 1px solid var(--stroke) !important;
  background: #fff !important;
  font-weight: 900 !important;
}
.ini_lit_over .ini_uib_capsule [data-testid="column"]:nth-child(2) button{
  background: var(--litOver) !important;
  border-color: #c7d2fe !important;
}
.ini_lit_quiz .ini_uib_capsule [data-testid="column"]:nth-child(3) button{
  background: var(--litQuiz) !important;
  border-color: #ddd6fe !important;
}
.ini_hint{
  margin-top: 6px;
  font-size: 11px;
  color: var(--muted);
  padding-left: 10px;
  display:flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  line-height: 1.2;
}
.ini_hint b{ color: var(--ink); }

.ini_session_row{
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:8px;
  height:75px;
  min-height:75px;
  padding:8px 3px;
  margin:0;
  border-bottom:1px solid rgba(148,163,184,.16);
}
.ini_session_row:last-child{border-bottom:0;}
.ini_sidebar_link.ini_session_lead{display:grid !important; grid-template-columns:36px minmax(0,1fr); align-items:center; column-gap:10px; min-width:0; flex:1; height:100%; padding:0 !important;}
.ini_session_icon{display:block; width:36px; height:36px; align-self:center; color:#111827;}
.ini_session_copy{display:flex; flex-direction:column; justify-content:center; min-width:0; height:100%;}
.ini_session_title{display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:15.5px; font-weight:540; line-height:1.2; color:var(--ink);}
.ini_session_date{font-size:12.5px; font-weight:430; color:var(--muted); margin-top:4px; line-height:1.1;}

.ini_session_menu{
  position:relative;
  min-width:20px;
  text-align:right;
  opacity:.86;
  transition:opacity 0.15s ease;
}

.ini_session_row:hover .ini_session_menu{
  opacity:1;
}

.ini_session_menu details{
  position:relative;
}

.ini_session_menu summary{
  list-style:none;
  cursor:pointer;
  color:#667085;
  font-size:24px;
  line-height:1;
  user-select:none;
}

.ini_session_menu summary::-webkit-details-marker{
  display:none;
}

/* Compact mockup-style chat history: five entries before "See more". */
.ini-chat-session-list{
  max-height:none;
  padding-right:1px;
}
.ini_chat_session_row{
  height:62px;
  min-height:62px;
  gap:5px;
  padding:5px 1px;
}
.ini_chat_session_row .ini_sidebar_link.ini_session_lead{
  grid-template-columns:24px minmax(0,1fr);
  column-gap:9px;
}
.ini_chat_session_row .ini_session_icon{
  width:24px;
  height:24px;
}
.ini_chat_session_row .ini_session_title{
  font-size:11px;
  line-height:1.16;
}
.ini_chat_session_row .ini_session_date{
  font-size:11px;
  margin-top:2px;
}
.ini_chat_session_row .ini_session_menu{
  min-width:17px;
}
.ini_chat_session_row .ini_session_menu summary{
  font-size:21px;
}

.ini_session_dropdown{
  position:absolute;
  right:0;
  top:20px;
  min-width:90px;
  background:#fff;
  border:1px solid var(--stroke);
  border-radius:10px;
  box-shadow:0 8px 24px rgba(15,23,42,0.08);
  padding:6px 0;
  z-index:999;
}

.ini_session_dropdown a{
  display:block;
  padding:7px 10px;
  text-decoration:none !important;
  color:var(--ink) !important;
  font-size:13px;
}

.ini_session_dropdown a:hover{
  background:#f8fafc;
}

/* Make chat look cleaner */
.stChatMessage{
  padding-top: 0.25rem !important;
  padding-bottom: 0.25rem !important;
}
.stChatMessage .stMarkdown{
  line-height: 1.38;
}

/* Follow-up / session links */
.ini_plain_link{
  display:block;
  text-decoration:none !important;
  color: var(--ink) !important;
  text-align:left !important;
  margin: 6px 0;
  line-height: 1.55;
  border:none !important;
  outline:none !important;
  background:transparent !important;
  padding:0 !important;
  font-size: 0.95rem;
}
.ini_plain_link:hover{
  text-decoration:none !important;
}
.ini_popup_resume{
  display:block;
  margin:4px 0 14px;
  padding:10px 14px !important;
  border:1px solid transparent;
  border-radius:10px;
  color:#26303d !important;
  background:
    linear-gradient(135deg, rgba(255,255,255,.98), rgba(241,243,246,.94) 58%, rgba(224,228,233,.9)) padding-box,
    linear-gradient(90deg, transparent, rgba(139,148,160,.58) 50%, transparent) border-box !important;
  box-shadow:
    0 10px 28px rgba(31,41,55,.08),
    inset 0 1px 0 rgba(255,255,255,.92);
  font-weight:400;
  text-align:center !important;
  transition:transform .16s ease, box-shadow .16s ease, color .16s ease;
}
.ini_popup_resume:hover{
  color:#111827 !important;
  background:
    linear-gradient(135deg, #ffffff, #f4f5f7 58%, #e6e9ed) padding-box,
    linear-gradient(90deg, transparent, rgba(112,121,133,.72) 50%, transparent) border-box !important;
  box-shadow:
    0 13px 32px rgba(31,41,55,.12),
    inset 0 1px 0 #ffffff;
  transform:translateY(-1px);
}
.ini_sidebar_link{
  display:block;
  text-decoration:none !important;
  color: var(--ink) !important;
  text-align:left !important;
  padding: 5px 0;
  line-height: 1.4;
  font-size:12.5px;
  font-weight:520;
}
.ini_sidebar_link.ini_session_lead{display:grid !important;}
.ini_sidebar_link:hover{
  text-decoration:none !important;
}
.ini_popup_section{
  margin-top: 8px;
}

/* Responsive */
@media (max-width: 720px){
  html,
  body,
  [data-testid="stApp"],
  [data-testid="stAppViewContainer"],
  [data-testid="stMain"]{
    width: 100% !important;
    max-width: 100vw !important;
    overflow-x: clip !important;
  }

  /* Keep mobile navigation compact without covering the entire display. */
  [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"]){
    position: fixed !important;
    inset: 0 auto 0 0 !important;
    z-index: 2147482000 !important;
    width: min(70vw, 320px) !important;
    min-width: 0 !important;
    max-width: 320px !important;
    height: 100dvh !important;
    transform: none !important;
    background: #f5f6f8 !important;
    border-right: 1px solid rgba(15, 23, 42, 0.08) !important;
    box-shadow: 18px 0 42px rgba(15, 23, 42, 0.14) !important;
    overflow-y: auto !important;
    overflow-x: hidden !important;
  }

  [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"]) .block-container{
    width: 100% !important;
    max-width: none !important;
    margin-inline: 0 !important;
    padding-inline: 18px !important;
  }

  .ini-sidebar-footer, .st-key-account_profile_footer{
    left:18px;
    width:calc(min(70vw, 320px) - 36px);
  }

  [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
  [data-testid="stSidebarCollapseButton"]{
    position: absolute !important;
    top: 12px !important;
    right: 12px !important;
    z-index: 2147482001 !important;
  }

  .main .block-container{ padding-left: 1rem; padding-right: 1rem; }
  .ini_uib_capsule{ padding: 10px 10px; }
  .ini_uib_capsule [data-testid="stHorizontalBlock"]{
    flex-wrap: wrap !important;
    gap: 8px !important;
  }
  .ini_uib_capsule [data-testid="column"]:nth-child(1){
    flex: 1 1 100% !important;
  }
  .ini_uib_capsule [data-testid="column"]:nth-child(2),
  .ini_uib_capsule [data-testid="column"]:nth-child(3),
  .ini_uib_capsule [data-testid="column"]:nth-child(4){
    flex: 0 0 auto !important;
  }
}

/* Preserve Streamlit material icon fonts */

/* Keep custom expander arrows */
.stExpander summary::before {
  content: "➤";
  display: inline-block;
  margin-right: 6px;
  font-size: 15px;
}

.stExpander details[open] > summary::before {
  content: "▼";
}


div[data-testid="stVerticalBlockBorderWrapper"]{
  background:linear-gradient(180deg, #ffffff 0%, #fbfcff 100%) !important;
  border:1px solid #eceff4 !important;
  border-radius:18px !important;
  padding:18px !important;
  margin:14px 0 20px 0 !important;
  box-shadow:0 12px 32px rgba(15,23,42,0.055) !important;
  overflow:hidden !important;
}

div[data-testid="stVerticalBlockBorderWrapper"] > div{
  background:#ffffff !important;
}

/* Interrogate question mini wrappers */
div.stButton > button {
  width:100% !important;
  text-align:left !important;
  justify-content:flex-start !important;
  white-space:normal !important;
  height:auto !important;
  line-height:1.45 !important;
  padding:12px 14px !important;
  margin:5px 0 !important;

  background:#ffffff !important;
  color:#111827 !important;
  border:1px solid #e5e7eb !important;
  border-radius:14px !important;
  box-shadow:0 1px 4px rgba(15,23,42,0.05) !important;
}

/* Hover polish */
div.stButton > button:hover {
  background:#f8fafc !important;
  border-color:#d1d5db !important;
}

.ini-topic-profile {
  margin: 12px 0 20px;
  padding: 18px;
  border: 1px solid #eceff4;
  border-radius: 18px;
  background: #ffffff;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.055);
}
.ini-topic-profile__title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  color: #f51b3f;
  font-size: 16.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.ini-topic-profile__mark {
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: #fff1f4;
  border: 1px solid #ffd0da;
  box-shadow: inset 0 0 0 5px #f51b3f;
}
.ini-topic-profile__grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.ini-topic-profile__item {
  min-height: 74px;
  padding: 13px 14px;
  border: 1px solid #f0f2f6;
  border-radius: 14px;
  background: #f7f8fa;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.035);
}
.ini-topic-profile__label {
  margin-bottom: 6px;
  color: #7b8493;
  font-size: 11px;
  font-weight: 700;
  text-transform: none;
}
.ini-topic-profile__value {
  color: #17211f;
  font-size: 15px;
  line-height: 1.4;
}
.ini-nc-prerequisites-panel {
  padding: 18px 18px 17px;
  border-color: #e9edf3;
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.045);
}
.ini-nc-prerequisites-panel .ini-topic-profile__title {
  margin-bottom: 11px;
  color: #17211f;
}
.ini-nc-prerequisites-panel__content {
  padding: 2px 0 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: #3f4858;
  font-size: 15px;
  line-height: 1.55;
  box-shadow: 0 6px 18px rgba(15, 23, 42, 0.025);
}
.ini-topic-profile.ini-conversation-profile {
  height: 100%;
  min-height: 176px;
  margin: 0;
  padding: 14px;
  border-radius: 16px;
  box-shadow: 0 9px 24px rgba(15, 23, 42, 0.045);
}
.ini-conversation-profile .ini-topic-profile__title {
  margin-bottom: 10px;
  color: #17211f;
  font-size: 12px;
}
.ini-conversation-profile .ini-topic-profile__grid {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px;
}
.ini-conversation-profile .ini-topic-profile__item {
  min-height: 58px;
  padding: 9px 10px;
  border-radius: 11px;
  box-shadow: none;
}
.ini-conversation-profile .ini-topic-profile__item:last-child:nth-child(odd) {
  grid-column: 1 / -1;
}
.ini-conversation-profile .ini-topic-profile__label {
  margin-bottom: 3px;
  font-size: 8px;
}
.ini-conversation-profile .ini-topic-profile__value {
  font-size: 11px;
  line-height: 1.3;
}
@media (max-width: 700px) {
  .ini-topic-profile__grid { grid-template-columns: 1fr; }
  .ini-conversation-profile .ini-topic-profile__grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.ini-nc-section-title {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 18px 0 10px;
  color: #111827;
  font-size: 17px;
  font-weight: 850;
  letter-spacing: 0;
}
.ini-nc-section-title__mark {
  width: 25px;
  height: 25px;
  border-radius: 10px;
  background: #fff1f4;
  border: 1px solid #ffd0da;
  position: relative;
}
.ini-nc-section-title__mark::after {
  content: "";
  position: absolute;
  inset: 7px;
  border-radius: 999px;
  background: #f51b3f;
}
.ini-nc-section-subtitle {
  margin: -3px 0 14px 35px;
  color: #667085;
  font-size: 13px;
  line-height: 1.45;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title) {
  position: relative !important;
  margin: 16px 0 22px !important;
  padding: 20px !important;
  border: 1px solid #e8ebf1 !important;
  border-radius: 20px !important;
  background: linear-gradient(145deg, #ffffff 0%, #fbfcff 72%, #fff7f8 100%) !important;
  box-shadow: 0 14px 34px rgba(15, 23, 42, 0.065) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title)::before {
  content: "";
  position: absolute;
  top: 0;
  left: 20px;
  right: 20px;
  height: 3px;
  border-radius: 0 0 99px 99px;
  background: linear-gradient(90deg, #f51b3f 0%, #ff8ba0 42%, rgba(255, 139, 160, 0) 82%);
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title) > div {
  background: transparent !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title) .ini-nc-section-title {
  margin-top: 0;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title) .ini-nc-section-subtitle {
  padding-bottom: 12px;
  border-bottom: 1px solid #eef0f4;
}
.ini-nc-section-title {
  width: fit-content;
  padding: 7px 11px;
  border: 1px solid #ffd4dd;
  border-radius: 12px;
  background: #fff4f6;
  color: #f51b3f;
  font-size: 16.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.ini-nc-section-title__mark {
  width: 16px;
  height: 16px;
  border-radius: 999px;
  box-shadow: inset 0 0 0 4px #f51b3f;
}
.ini-nc-section-title__mark::after {
  display: none;
}
.ini-nc-section-subtitle {
  margin-left: 30px;
  font-size: 14px;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-section-title) [data-testid="stMarkdownContainer"] > p {
  color: #3f4858;
  line-height: 1.65;
}
.ini-nc-intro-copy {
  margin: 0;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  color: #17211f;
  font-size: 15px;
  line-height: 1.55;
}
.ini-nc-intro-copy__section {
  margin: 0 0 14px;
  padding-left: 12px;
  border-left: 1px solid rgba(148, 163, 184, 0.26);
}
.ini-nc-intro-copy__section:last-child {
  margin-bottom: 0;
}
.ini-nc-intro-copy__heading {
  margin: 0 0 5px;
  color: #364152;
  font-size: 14.5px;
  font-weight: 550;
  line-height: 1.35;
}
.ini-nc-intro-copy__list {
  margin: 5px 0 0;
  padding-left: 18px;
}
.ini-nc-intro-copy__lead {
  margin-bottom: 7px !important;
}
.ini-nc-intro-copy__list li {
  margin: 0 0 5px;
  padding-left: 2px;
}
.ini-nc-intro-copy__list li::marker {
  color: #9aa5b5;
  font-size: 0.78em;
}
.ini-nc-prerequisites-list {
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 30px;
  row-gap: 9px;
  list-style: none;
}
.ini-nc-prerequisites-list li {
  position: relative;
  margin: 0;
  padding-left: 16px;
  color: #3f4858;
  line-height: 1.5;
}
.ini-nc-prerequisites-list li::before {
  position: absolute;
  top: 0.64em;
  left: 1px;
  width: 4px;
  height: 4px;
  border-radius: 999px;
  background: #9aa5b5;
  content: "";
}
@media (max-width: 700px) {
  .ini-nc-prerequisites-list {
    grid-template-columns: 1fr;
  }
}
.ini-nc-intro-copy p {
  margin: 0;
}
.ini-nc-intro-copy p:last-child {
  margin-bottom: 0;
}
.ini-nc-followup-panel .ini-topic-profile__grid {
  display: flex;
  flex-direction: column;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 10px;
}
a.ini-nc-followup-panel__item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 0;
  max-width: min(100%, 560px);
  padding: 10px 13px;
  border: 1px solid #f0f2f6;
  border-radius: 999px;
  background: #f7f8fa;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.035);
  color: #17211f !important;
  font-size: 15px;
  font-weight: 400;
  line-height: 1.45;
  text-decoration: none !important;
}
a.ini-nc-followup-panel__item:hover {
  border-color: #d9dee7;
  background: #fbfcff;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.07);
}
.ini-nc-followup-panel__arrow {
  flex: 0 0 auto;
  margin-left: 14px;
  color: #667085;
  font-size: 16px;
}
.ini-nc-learning-paths {
  padding: 18px;
}
.ini-nc-your-question {
  padding: 20px 22px;
}
.ini-nc-your-question__prompt {
  margin: 2px 0 18px;
  color: #172033;
  font-size: clamp(18px, 1.4vw, 22px);
  font-weight: 550;
  line-height: 1.48;
  letter-spacing: -0.012em;
}
.ini-nc-your-question__insight {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
  padding-top: 15px;
  border-top: 1px solid #f0f2f5;
}
.ini-nc-your-question__label {
  margin-bottom: 5px;
  color: #7b8493;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.01em;
  text-transform: none;
}
.ini-nc-your-question__value {
  color: #465164;
  font-size: 15px;
  font-weight: 400;
  line-height: 1.55;
}
.ini-nc-core-explanation {
  padding: 20px 22px 54px;
}
.ini-nc-core-explanation__overview {
  margin: 0 0 17px;
  color: #3f4858;
  font-size: 15px;
  line-height: 1.62;
}
.ini-nc-core-explanation__rule {
  position: relative;
  margin: 2px 0 12px 20px;
  padding: 34px 22px 18px;
  border: 1px solid rgba(238, 33, 72, 0.12);
  border-radius: 15px;
  background:
    radial-gradient(circle at 100% 0%, rgba(238, 33, 72, 0.065), transparent 42%),
    linear-gradient(135deg, rgba(255, 255, 255, 0.98), rgba(249, 250, 253, 0.92));
  box-shadow: 0 12px 30px rgba(23, 32, 51, 0.055);
  color: #172033;
  font-family: "Cambria Math", "STIX Two Math", Georgia, serif;
  font-size: clamp(18px, 1.45vw, 22px);
  font-weight: 600;
  line-height: 1.45;
  text-align: center;
  overflow-wrap: anywhere;
}
.ini-nc-core-explanation__rule-label {
  position: absolute;
  top: 10px;
  left: 14px;
  color: #172033;
  font-family: inherit;
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.02em;
}
.ini-nc-core-explanation__variables-label {
  margin: 0 0 8px 20px;
  color: #687083;
  font-size: 13px;
  font-weight: 650;
}
.ini-nc-core-explanation__variables {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px 28px;
  margin: 0 0 20px 20px;
}
.ini-nc-core-explanation__variable {
  color: #566173;
  font-size: 14px;
  line-height: 1.5;
}
.ini-nc-core-explanation__variable strong {
  color: #222d3d;
  font-weight: 750;
}
.ini-nc-core-explanation__steps {
  display: flex;
  flex-direction: column;
  gap: 13px;
  margin-left: 20px;
}
.ini-nc-core-explanation__step {
  padding-left: 15px;
  border-left: 2px solid #edf0f4;
  color: #465164;
  font-size: 15px;
  line-height: 1.58;
}
.ini-nc-core-explanation__step strong,
.ini-nc-core-explanation__insight strong,
.ini-nc-core-explanation__example strong {
  color: #202b3a;
  font-weight: 750;
}
.ini-nc-core-explanation__insight,
.ini-nc-core-explanation__example {
  margin: 18px 0 0 20px;
  color: #465164;
  font-size: 15px;
  line-height: 1.6;
}
.ini-nc-learning-loop {
  padding: 20px 22px;
}
.ini-nc-learning-loop__track {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px 34px;
  margin-top: 3px;
}
.ini-nc-learning-loop__stage {
  position: relative;
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
  min-width: 0;
}
.ini-nc-learning-loop__stage::after {
  position: absolute;
  top: 7px;
  right: -23px;
  color: #c3cad4;
  font-size: 15px;
  content: "→";
}
.ini-nc-learning-loop__stage:nth-child(3n)::after,
.ini-nc-learning-loop__stage:last-child::after {
  display: none;
}
.ini-nc-learning-loop__number {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: 1px solid #e3e7ed;
  border-radius: 50%;
  background: #f8f9fb;
  color: #394456;
  font-size: 11px;
  font-weight: 750;
}
.ini-nc-learning-loop__heading {
  margin: 1px 0 4px;
  color: #202b3a;
  font-size: 14px;
  font-weight: 750;
  line-height: 1.35;
}
.ini-nc-learning-loop__copy {
  color: #5a6576;
  font-size: 14px;
  line-height: 1.48;
}
.ini-nc-learning-loop__outcome {
  margin: 19px 0 0 40px;
  color: #465164;
  font-size: 14px;
  line-height: 1.55;
}
.ini-nc-learning-loop__outcome strong {
  color: #202b3a;
  font-weight: 750;
}
.ini-nc-continue-journey {
  padding: 21px 22px 20px;
}
.ini-nc-continue-journey__path {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0;
  margin-top: 3px;
}
.ini-nc-continue-journey__direction {
  position: relative;
  min-width: 0;
  padding: 2px 24px 3px;
}
.ini-nc-continue-journey__direction:first-child {
  padding-left: 0;
}
.ini-nc-continue-journey__direction:last-child {
  padding-right: 0;
}
.ini-nc-continue-journey__direction + .ini-nc-continue-journey__direction {
  border-left: 1px solid #edf0f4;
}
.ini-nc-continue-journey__number {
  display: block;
  margin-bottom: 7px;
  color: #d91639;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.06em;
}
.ini-nc-continue-journey__heading {
  margin-bottom: 6px;
  color: #202b3a;
  font-size: 15px;
  font-weight: 750;
  line-height: 1.38;
}
.ini-nc-continue-journey__copy {
  color: #5a6576;
  font-size: 14px;
  line-height: 1.55;
}
.ini-nc-continue-journey__destination {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid #f0f2f5;
  color: #465164;
  font-size: 14px;
  line-height: 1.58;
}
.ini-nc-continue-journey__destination strong {
  color: #202b3a;
  font-weight: 750;
}
div[class*="st-key-nc_core_explanation_more_"] {
  position: relative;
  z-index: 1;
  width: fit-content;
  margin: -51px 0 17px 22px;
}
div[class*="st-key-nc_core_explanation_more_"] button {
  min-height: 0 !important;
  padding: 2px 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  color: #d91639 !important;
  font-size: 13px !important;
  font-weight: 700 !important;
  box-shadow: none !important;
}
div[class*="st-key-nc_core_explanation_more_"] button:hover {
  color: #a90f2d !important;
  text-decoration: underline;
}
@media (max-width: 700px) {
  .ini-nc-your-question__insight {
    grid-template-columns: 1fr;
    gap: 14px;
  }
  .ini-nc-core-explanation__variables {
    grid-template-columns: 1fr;
  }
  .ini-nc-core-explanation__rule,
  .ini-nc-core-explanation__variables,
  .ini-nc-core-explanation__steps,
  .ini-nc-core-explanation__insight,
  .ini-nc-core-explanation__example {
    margin-left: 10px;
  }
  .ini-nc-learning-loop__track {
    grid-template-columns: 1fr;
    gap: 16px;
  }
  .ini-nc-learning-loop__stage::after {
    top: auto;
    right: auto;
    bottom: -15px;
    left: 8px;
    content: "↓";
  }
  .ini-nc-learning-loop__stage:nth-child(3n)::after {
    display: block;
  }
  .ini-nc-learning-loop__stage:last-child::after {
    display: none;
  }
  .ini-nc-learning-loop__outcome {
    margin-left: 36px;
  }
  .ini-nc-continue-journey__path {
    grid-template-columns: 1fr;
    gap: 15px;
  }
  .ini-nc-continue-journey__direction,
  .ini-nc-continue-journey__direction:first-child,
  .ini-nc-continue-journey__direction:last-child {
    padding: 0 0 15px;
  }
  .ini-nc-continue-journey__direction + .ini-nc-continue-journey__direction {
    padding-top: 15px;
    border-top: 1px solid #edf0f4;
    border-left: 0;
  }
}
.ini-nc-learning-paths__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 22px 34px;
}
.ini-nc-learning-paths__group {
  min-width: 0;
}
.ini-nc-learning-paths__heading {
  margin: 0 0 8px;
  color: #263142;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.01em;
  text-transform: none;
}
.ini-nc-learning-paths__list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.ini-nc-learning-paths__list li {
  position: relative;
  margin: 0 0 7px;
  padding-left: 15px;
  color: #465164;
  font-size: 15px;
  font-weight: 400;
  line-height: 1.48;
}
.ini-nc-learning-paths__list li:last-child {
  margin-bottom: 0;
}
.ini-nc-learning-paths__list li::before {
  position: absolute;
  top: 0.65em;
  left: 1px;
  width: 4px;
  height: 4px;
  border-radius: 999px;
  background: #9aa5b5;
  content: "";
}
@media (max-width: 700px) {
  .ini-nc-learning-paths__grid {
    grid-template-columns: 1fr;
    gap: 18px;
  }
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker) {
  position: relative !important;
  margin: 12px 0 20px !important;
  padding: 18px !important;
  border: 1px solid #eceff4 !important;
  border-radius: 18px !important;
  background: #ffffff !important;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.055) !important;
}
.st-key-root_response_card,
div[class*="st-key-branch_response_card_"]:not([class*="_row"]):not([class*="_clarification_cta_"]):not([class*="_answer_tabs"]):not([class*="_open_knowledge_structure"]):not([class*="_question_intelligence_hide_answers"]) {
  width: min(1180px, 100%) !important;
  margin: 0 !important;
  padding: 18px !important;
  border: 0 !important;
  border-radius: 20px !important;
  background: #ffffff !important;
  box-shadow: 0 14px 34px rgba(15, 23, 42, 0.045) !important;
}
.st-key-root_response_card > div,
div[class*="st-key-branch_response_card_"]:not([class*="_row"]):not([class*="_clarification_cta_"]):not([class*="_answer_tabs"]):not([class*="_open_knowledge_structure"]):not([class*="_question_intelligence_hide_answers"]) > div {
  background: transparent !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-carm-response-surface) {
  border: 0 !important;
  background:
    radial-gradient(circle at 8% 0%, rgba(245, 27, 63, 0.035), transparent 28%),
    #ffffff !important;
  box-shadow:
    0 22px 52px rgba(15, 23, 42, 0.075),
    0 2px 7px rgba(15, 23, 42, 0.035) !important;
}
.ini-carm-response-surface {
  display: none;
}
div[class*="st-key-root_response_card_row"],
div[class*="st-key-branch_response_card_"][class*="_row"] {
  width: min(1220px, 100%) !important;
  margin: 14px 0 20px !important;
  padding: 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  align-items: flex-start !important;
  gap: 10px !important;
}
.ini-response-avatar {
  width: 18px !important;
  height: 30px !important;
  min-width: 18px !important;
  max-width: 18px !important;
  object-fit: contain;
  display: block;
  margin: 18px 0 0 1px;
  filter: drop-shadow(0 3px 7px rgba(245, 27, 63, 0.16));
}
.ini-qmap-avatar-anchor {
  position: relative;
  height: 0;
  overflow: visible;
  z-index: 3;
}
.ini-qmap-avatar-anchor img {
  position: absolute;
  top: 18px;
  left: -27px;
  width: 18px !important;
  height: 30px !important;
  max-width: 18px !important;
  object-fit: contain;
  filter: drop-shadow(0 3px 7px rgba(245, 27, 63, 0.16));
}
@media (max-width: 700px) {
  .ini-qmap-avatar-anchor img {
    left: 2px;
  }
  .st-key-root_response_card,
  div[class*="st-key-branch_response_card_"]:not([class*="_row"]):not([class*="_clarification_cta_"]):not([class*="_answer_tabs"]):not([class*="_open_knowledge_structure"]):not([class*="_question_intelligence_hide_answers"]) {
    width: calc(100% - 28px) !important;
    margin-left: 28px !important;
  }
}
.ini-casual-response-copy {
  display: none;
}
div[data-testid="stColumn"]:has(.ini-casual-response-copy) {
  padding: 13px 10px 10px 3px !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
div[data-testid="stColumn"]:has(.ini-casual-response-copy) p {
  margin: 0 !important;
  color: #273142 !important;
  font-size: 16px !important;
  line-height: 1.65 !important;
  font-weight: 400 !important;
}
div[class*="clarification_cta"] button {
  min-width: 150px !important;
  justify-content: flex-start !important;
  padding: 10px 15px !important;
  border: 1px solid #e3e7ed !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.085) !important;
  color: #273142 !important;
  font-size: 14px !important;
  font-weight: 500 !important;
  letter-spacing: 0 !important;
  transition: transform 150ms ease, border-color 150ms ease, box-shadow 150ms ease !important;
}
div[class*="clarification_cta"] [data-testid="stElementContainer"],
div[class*="clarification_cta"] [data-testid="stButton"] {
  background: transparent !important;
  border: 0 !important;
  box-shadow: none !important;
  padding: 0 !important;
}
div[class*="discussion_question_"] button {
  width: 100% !important;
  max-width: 100% !important;
  justify-content: flex-start !important;
  text-align: left !important;
  padding: 14px 16px !important;
  border: 0 !important;
  border-radius: 15px !important;
  background: #ffffff !important;
  color: #263142 !important;
  font-size: 15px !important;
  font-weight: 450 !important;
  box-shadow: 0 13px 30px rgba(15, 23, 42, 0.13) !important;
  transition: transform 150ms ease, border-color 150ms ease, box-shadow 150ms ease !important;
}
div[class*="discussion_question_"] button:hover {
  transform: translateY(-1px) !important;
  box-shadow: 0 17px 38px rgba(15, 23, 42, 0.16) !important;
}
div[class*="discussion_question_"] button p {
  width: 100% !important;
  margin: 0 !important;
  text-align: left !important;
}
div[class*="discussion_question_"] button > div,
div[class*="discussion_question_"] button [data-testid="stMarkdownContainer"] {
  width: 100% !important;
  justify-content: flex-start !important;
  text-align: left !important;
}
div[class*="discussion_question_"] [data-testid="stElementContainer"],
div[class*="discussion_question_"] [data-testid="stButton"] {
  width: 100% !important;
  padding: 0 !important;
  border: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
.ini-discussion-question-inner {
  margin-bottom: 12px;
  padding: 13px 15px;
  border: 1px solid #e8ebf0;
  border-radius: 13px;
  background: #f7f8fa;
  color: #172033;
  font-size: 15px;
  line-height: 1.55;
}
div[class*="discussion_answer_card_"] {
  border: 1px solid #e7eaf0 !important;
  border-radius: 18px !important;
  background: #ffffff !important;
  box-shadow: 0 14px 34px rgba(15, 23, 42, 0.065) !important;
  padding: 18px !important;
}
div[class*="st-key-discussion_more_"] [data-testid="stElementContainer"],
div[class*="st-key-discussion_explain_"] [data-testid="stElementContainer"],
div[class*="st-key-discussion_previous_"] [data-testid="stElementContainer"],
div[class*="st-key-discussion_next_"] [data-testid="stElementContainer"],
div[class*="st-key-discussion_more_"] [data-testid="stButton"],
div[class*="st-key-discussion_explain_"] [data-testid="stButton"],
div[class*="st-key-discussion_previous_"] [data-testid="stButton"],
div[class*="st-key-discussion_next_"] [data-testid="stButton"] {
  padding: 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
div[class*="st-key-discussion_more_"] button,
div[class*="st-key-discussion_explain_"] button,
div[class*="st-key-discussion_previous_"] button,
div[class*="st-key-discussion_next_"] button {
  min-width: 0 !important;
  width: auto !important;
  height: 36px !important;
  padding: 7px 13px !important;
  border: 1px solid #e1e5eb !important;
  border-radius: 11px !important;
  background: #ffffff !important;
  color: #465164 !important;
  font-size: 13px !important;
  font-weight: 500 !important;
  letter-spacing: 0 !important;
  box-shadow: 0 5px 14px rgba(15, 23, 42, 0.065) !important;
  transition: transform 140ms ease, border-color 140ms ease, box-shadow 140ms ease !important;
}
div[class*="st-key-discussion_more_"] button:hover,
div[class*="st-key-discussion_explain_"] button:hover,
div[class*="st-key-discussion_previous_"] button:hover,
div[class*="st-key-discussion_next_"] button:hover {
  transform: translateY(-1px) !important;
  border-color: #cfd5de !important;
  color: #1f2937 !important;
  box-shadow: 0 8px 18px rgba(15, 23, 42, 0.09) !important;
}
div[class*="clarification_cta"] button:hover {
  transform: translateY(-1px) !important;
  border-color: #cbd2dc !important;
  box-shadow: 0 14px 30px rgba(15, 23, 42, 0.115) !important;
  color: #111827 !important;
}
div[class*="clarification_cta"] button:focus {
  box-shadow: 0 0 0 3px rgba(245, 27, 63, 0.10), 0 10px 25px rgba(15, 23, 42, 0.07) !important;
}
.st-key-root_question_map_panel,
div[class*="st-key-branch_question_map_panel_"] {
  background: #ffffff !important;
  border: 1px solid #eceff4 !important;
  border-radius: 18px !important;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.055) !important;
}
.st-key-root_question_map_content,
div[class*="st-key-branch_question_map_content_"] {
  margin-top: 2px;
  padding: 12px !important;
  border: 1px solid #edf0f4 !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.035) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker) > div {
  background: transparent !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stCheckbox"] {
  width: fit-content;
  margin: 0;
  padding: 7px 10px;
  border: 1px solid #eef0f4;
  border-radius: 12px;
  background: #ffffff;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stRadio"] {
  margin: 0 0 12px;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
}
.ini-nc-knowledge-map {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  padding: 17px 17px 15px;
  overflow: hidden;
}
.ini-nc-overview-grid {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 7fr);
  align-items: stretch;
  gap: 14px;
  margin: 12px 0 20px;
}
.ini-nc-overview-grid > .ini-topic-profile {
  height: 420px;
  min-width: 0;
  margin: 0;
  box-sizing: border-box;
}
.ini-nc-overview-grid--single {
  grid-template-columns: 1fr;
}
.ini-nc-overview-grid .ini-topic-profile__title {
  flex: 0 0 auto;
}
.ini-nc-knowledge-map__compact {
  display: flex;
  flex: 1 1 auto;
  width: 100%;
  min-height: 0;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  padding-top: 8px;
  box-sizing: border-box;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__node {
  box-sizing: border-box;
  width: 100%;
  padding: 7px 10px;
  border-radius: 12px;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__node strong {
  font-size: 12px;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__node span {
  font-size: 11px;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__node--question {
  width: fit-content;
  max-width: 100%;
  padding: 8px 14px;
  border-radius: 999px;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__node--question strong {
  font-size: 14px;
  line-height: 1.25;
  overflow-wrap: normal;
  word-break: normal;
}
.ini-nc-knowledge-map__compact .ini-nc-knowledge-map__connector {
  height: 7px;
}
.ini-nc-knowledge-map__compact-stages {
  position: relative;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  width: 100%;
  min-width: 0;
}
.ini-nc-knowledge-map__compact-stages::before {
  position: absolute;
  top: -8px;
  bottom: -8px;
  left: 50%;
  width: 1px;
  background: #d8dde5;
  content: "";
}
.ini-nc-knowledge-map__compact-stage {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 6px 7px;
  border: 1px solid #e7eaf0;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.96);
  box-shadow: 0 7px 18px rgba(15, 23, 42, 0.04);
  color: #4d586b;
  font-size: 11px;
  line-height: 1.2;
  min-width: 0;
  box-sizing: border-box;
}
.ini-nc-knowledge-map__compact-stage > span:last-child {
  min-width: 0;
  overflow-wrap: normal;
  word-break: normal;
  hyphens: none;
}
.ini-nc-knowledge-map__compact-stage-number {
  flex: 0 0 auto;
  color: #8a93a3;
  font-size: 9px;
  font-weight: 700;
}
.ini-nc-knowledge-map__flow {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 2px 0 0;
}
.ini-nc-knowledge-map__node {
  position: relative;
  width: min(100%, 560px);
  padding: 12px 18px;
  border: 1px solid #e8ebf1;
  border-radius: 14px;
  background: linear-gradient(145deg, #ffffff, #f7f8fb);
  box-shadow: 0 10px 25px rgba(15, 23, 42, 0.055);
  color: #172033;
  text-align: center;
}
.ini-nc-knowledge-map__node strong {
  display: block;
  font-size: 14px;
  font-weight: 700;
}
.ini-nc-knowledge-map__node span {
  display: block;
  margin-top: 3px;
  color: #6b7280;
  font-size: 13px;
}
.ini-nc-knowledge-map__node--question {
  width: fit-content;
  max-width: min(88%, 620px);
  padding: 11px 26px;
  border: 1.5px solid #f21f46;
  border-radius: 999px;
  background: #ffffff;
  box-shadow: 0 10px 24px rgba(242, 31, 70, 0.12);
  color: #e7193f;
}
.ini-nc-knowledge-map__node--question strong {
  font-size: 17px;
  font-weight: 750;
  line-height: 1.45;
}
.ini-nc-knowledge-map__connector {
  width: 1px;
  height: 22px;
  background: #cfd5df;
}
.ini-nc-knowledge-map__branches {
  position: relative;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 12px;
  width: 100%;
  padding-top: 18px;
}
.ini-nc-knowledge-map__branches::before {
  position: absolute;
  top: 0;
  left: 12%;
  right: 12%;
  height: 1px;
  background: #cfd5df;
  content: "";
}
.ini-nc-knowledge-map__branch {
  position: relative;
  flex: 1 1 220px;
  max-width: calc(33.333% - 8px);
  min-width: 0;
  padding: 14px 15px 15px;
  border: 1px solid #e8ebf1;
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.88);
  box-shadow: 0 9px 24px rgba(15, 23, 42, 0.045);
}
.ini-nc-knowledge-map__branch::before {
  position: absolute;
  top: -18px;
  left: 50%;
  width: 1px;
  height: 18px;
  background: #cfd5df;
  content: "";
}
.ini-nc-knowledge-map__branch-title {
  margin-bottom: 5px;
  color: #172033;
  font-size: 12px;
  font-weight: 700;
}
.ini-nc-knowledge-map__branch-index {
  display: block;
  margin-bottom: 7px;
  color: #8a93a3;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.04em;
}
.ini-nc-knowledge-map__branch-copy {
  color: #596274;
  font-size: 12px;
  line-height: 1.5;
}
.ini-nc-knowledge-map__node--continue {
  width: min(100%, 620px);
  border-color: #dfe3ea;
  background: #ffffff;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.045);
}
.ini-nc-knowledge-map__levels {
  width: 100%;
}
.ini-nc-knowledge-map__level {
  display: grid;
  grid-template-columns: minmax(145px, 0.32fr) minmax(0, 1.68fr);
  gap: 12px;
  width: 100%;
}
.ini-nc-knowledge-map__level-heading {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 100%;
  padding: 14px 15px;
  border: 1px solid #e4e8ef;
  border-radius: 14px;
  background: linear-gradient(145deg, #ffffff, #f7f8fb);
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.04);
  color: #172033;
  font-size: 13.5px;
  font-weight: 700;
}
.ini-nc-knowledge-map__level-number {
  display: inline-grid;
  place-items: center;
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: #edf0f5;
  color: #596274;
  font-size: 11px;
}
.ini-nc-knowledge-map__questions {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.ini-nc-knowledge-map__question {
  padding: 13px 15px;
  border: 1px solid #e7eaf0;
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.94);
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.04);
  color: #4d586b;
  font-size: 13.5px;
  line-height: 1.58;
}
.ini-nc-knowledge-map__level-connector {
  width: 1px;
  height: 16px;
  margin: 0 auto;
  background: #cfd5df;
}
.ini-nc-knowledge-map__organic-tree {
  position: relative;
  width: 100%;
  padding: 8px 0 4px;
}
.ini-nc-knowledge-map__organic-tree::before {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  width: 1px;
  background: linear-gradient(180deg, #c8ced8 0%, #d9dee6 78%, rgba(217, 222, 230, 0.18) 100%);
  content: "";
}
.ini-nc-knowledge-map__branch-flow {
  position: relative;
  width: 50%;
  min-height: 126px;
  padding-bottom: 22px;
}
.ini-nc-knowledge-map__branch-flow--left {
  margin-right: 50%;
  padding-right: 54px;
}
.ini-nc-knowledge-map__branch-flow--right {
  margin-left: 50%;
  padding-left: 54px;
}
.ini-nc-knowledge-map__branch-junction {
  position: absolute;
  top: 24px;
  width: 54px;
  height: 24px;
  border-top: 1px solid #c8ced8;
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-junction {
  right: 0;
  border-right: 1px solid #c8ced8;
  border-radius: 0 16px 0 0;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__branch-junction {
  left: 0;
  border-left: 1px solid #c8ced8;
  border-radius: 16px 0 0 0;
}
.ini-nc-knowledge-map__branch-junction::after {
  position: absolute;
  top: -5px;
  width: 9px;
  height: 9px;
  border: 2px solid #ffffff;
  border-radius: 50%;
  background: #f51b3f;
  box-shadow: 0 0 0 1px #d4d9e1;
  content: "";
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-junction::after {
  right: -5px;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__branch-junction::after {
  left: -5px;
}
.ini-nc-knowledge-map__branch-content {
  position: relative;
}
.ini-nc-knowledge-map__branch-heading {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 42px;
  margin-bottom: 10px;
  color: #172033;
  font-size: 15px;
  line-height: 1.35;
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-heading {
  justify-content: flex-end;
}
.ini-nc-knowledge-map__branch-number {
  display: inline-grid;
  place-items: center;
  flex: 0 0 31px;
  width: 31px;
  height: 31px;
  border: 1px solid #dfe4eb;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 6px 16px rgba(15, 23, 42, 0.055);
  color: #667085;
  font-size: 11px;
  font-weight: 750;
}
.ini-nc-knowledge-map__leaves {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.ini-nc-knowledge-map__leaves::before {
  position: absolute;
  top: -10px;
  bottom: 18px;
  width: 1px;
  background: #e0e4ea;
  content: "";
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaves::before {
  right: 15px;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaves::before {
  left: 15px;
}
.ini-nc-knowledge-map__leaf {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid rgba(222, 227, 235, 0.88);
  background: rgba(255, 255, 255, 0.88);
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.045);
  color: #4d586b;
  font-size: 15px;
  line-height: 1.55;
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf {
  margin-right: 16px;
  border-radius: 18px 8px 18px 18px;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf {
  margin-left: 16px;
  border-radius: 8px 18px 18px 18px;
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf:nth-child(2) {
  margin-left: 7%;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf:nth-child(2) {
  margin-right: 7%;
}
.ini-nc-knowledge-map__leaf::before {
  position: absolute;
  top: 18px;
  width: 16px;
  height: 1px;
  background: #e0e4ea;
  content: "";
}
.ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf::before {
  right: -17px;
}
.ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf::before {
  left: -17px;
}
.ini-nc-knowledge-map__leaf-dot {
  flex: 0 0 6px;
  width: 6px;
  height: 6px;
  margin-top: 8px;
  border-radius: 50%;
  background: #f51b3f;
}
.ini-nc-knowledge-map__leaf-copy {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
}
.ini-nc-knowledge-map__leaf-title {
  color: #172033;
  font-size: 14px;
  font-weight: 700;
  line-height: 1.4;
}
.ini-nc-knowledge-map__leaf-description {
  color: #667085;
  font-size: 13px;
  line-height: 1.5;
}
.ini-nc-knowledge-map__focus {
  position: relative;
  z-index: 5;
  flex: 0 0 auto;
  align-self: flex-end;
  margin-top: auto;
  padding-top: 7px;
}
.ini-nc-knowledge-map__focus > summary {
  display: inline-flex;
  align-items: center;
  padding: 2px 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  color: #d91639;
  cursor: pointer;
  font-size: 13px;
  font-weight: 700;
  list-style: none;
  outline: none;
}
.ini-nc-knowledge-map__focus > summary:hover {
  color: #a90f2d;
  text-decoration: underline;
}
.ini-nc-knowledge-map__focus > summary::-webkit-details-marker {
  display: none;
}
.ini-nc-knowledge-map__focus > summary::before {
  display: none;
}
.ini-nc-knowledge-map__focus > summary::before {
  content: "↗";
  color: #596274;
  font-size: 15px;
}
.ini-nc-knowledge-map__focus[open] > summary {
  display: flex;
  justify-content: flex-end;
  width: fit-content;
  margin: 0 0 10px auto;
}
.ini-nc-knowledge-map__focus[open] > summary span {
  display: none;
}
.ini-nc-knowledge-map__focus[open] > summary::after {
  content: "Close focus view";
}
.ini-nc-knowledge-map__focus-panel {
  position: static;
  box-sizing: border-box;
  width: 100%;
  height: auto;
  overflow: visible;
  padding: 0;
  background: transparent;
}
.ini-nc-knowledge-map__focus-surface {
  max-width: none;
  margin: 0 auto;
  padding: 28px 30px 34px;
  border: 1px solid #e0e4eb;
  border-radius: 22px;
  background: #ffffff;
  box-shadow: 0 28px 70px rgba(15, 23, 42, 0.14);
}
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open]) {
  display: block;
}
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open])
  > .ini-nc-intro-panel {
  display: none;
}
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open])
  > .ini-nc-knowledge-map {
  height: auto;
}
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open])
  > .ini-nc-knowledge-map > .ini-topic-profile__title,
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open])
  .ini-nc-knowledge-map__compact {
  display: none;
}
.ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open])
  .ini-nc-knowledge-map__focus {
  width: 100%;
  margin-top: 0;
}
.ini-nc-knowledge-map__focus-title {
  margin-bottom: 20px;
  color: #172033;
  font-size: 20px;
  font-weight: 700;
}
.ini-nc-knowledge-map__focus-panel .ini-nc-knowledge-map__level-heading,
.ini-nc-knowledge-map__focus-panel .ini-nc-knowledge-map__question {
  font-size: 15px;
}
.ini-nc-knowledge-map__focus-panel .ini-nc-knowledge-map__node--question strong {
  font-size: 19px;
}
@media (max-width: 760px) {
  .ini-nc-overview-grid:has(.ini-nc-knowledge-map__focus[open]) {
    width: calc(100vw - 24px);
    max-width: none;
    margin-left: calc(50% - 50vw + 12px);
  }
  .ini-nc-overview-grid {
    grid-template-columns: 1fr;
  }
  .ini-nc-overview-grid > .ini-topic-profile {
    height: auto;
    min-height: 390px;
  }
  .ini-nc-knowledge-map {
    overflow: visible;
  }
  .ini-nc-knowledge-map__compact {
    flex: 0 0 auto;
  }
  .ini-nc-knowledge-map__compact-stages {
    margin-bottom: 2px;
  }
  .ini-nc-knowledge-map__level {
    grid-template-columns: 1fr;
    gap: 8px;
  }
  .ini-nc-knowledge-map__level-heading {
    min-height: auto;
  }
  .ini-nc-knowledge-map__questions {
    grid-template-columns: 1fr;
  }
  .ini-nc-knowledge-map__focus-panel {
    padding: 58px 0 18px;
  }
  .ini-nc-knowledge-map__focus-surface {
    padding: 20px 12px 24px;
    -webkit-text-size-adjust: 100%;
    text-size-adjust: 100%;
  }
  .ini-nc-knowledge-map__focus[open] > summary {
    top: 14px;
    right: 14px;
  }
  .ini-nc-knowledge-map__organic-tree::before {
    left: 10px;
  }
  .ini-nc-knowledge-map__branch-flow,
  .ini-nc-knowledge-map__branch-flow--left,
  .ini-nc-knowledge-map__branch-flow--right {
    width: 100%;
    min-height: 0;
    margin: 0;
    padding: 0 0 20px 34px;
  }
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-heading,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__branch-heading {
    justify-content: flex-start;
  }
  .ini-nc-knowledge-map__branch-junction,
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-junction,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__branch-junction {
    top: 21px;
    left: 10px;
    width: 24px;
    height: 18px;
    border: 0;
    border-top: 1px solid #c8ced8;
    border-radius: 14px 0 0 0;
  }
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__branch-junction::after,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__branch-junction::after {
    left: -5px;
    right: auto;
  }
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaves::before,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaves::before {
    right: auto;
    left: 9px;
  }
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf,
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf:nth-child(2),
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf:nth-child(2) {
    margin-right: 0;
    margin-left: 9px;
    border-radius: 8px 18px 18px 18px;
  }
  .ini-nc-knowledge-map__branch-flow--left .ini-nc-knowledge-map__leaf::before,
  .ini-nc-knowledge-map__branch-flow--right .ini-nc-knowledge-map__leaf::before {
    right: auto;
    left: -10px;
  }
  .ini-nc-knowledge-map__branch-content,
  .ini-nc-knowledge-map__branch-heading,
  .ini-nc-knowledge-map__leaves,
  .ini-nc-knowledge-map__leaf,
  .ini-nc-knowledge-map__leaf-copy,
  .ini-nc-knowledge-map__leaf-title,
  .ini-nc-knowledge-map__leaf-description {
    min-width: 0;
    max-width: 100%;
  }
  .ini-nc-knowledge-map__branch-heading,
  .ini-nc-knowledge-map__leaf-title,
  .ini-nc-knowledge-map__leaf-description {
    overflow-wrap: anywhere;
    word-break: normal;
  }
}
@media (max-width: 760px) {
  .ini-nc-knowledge-map {
    padding: 18px 16px 19px;
  }
  .ini-nc-knowledge-map__branches {
    display: block;
    gap: 10px;
  }
  .ini-nc-knowledge-map__branches::before {
    left: 50%;
    right: auto;
    width: 1px;
    height: 100%;
  }
  .ini-nc-knowledge-map__branch {
    max-width: none;
    margin-left: 18px;
  }
  .ini-nc-knowledge-map__branch + .ini-nc-knowledge-map__branch {
    margin-top: 10px;
  }
  .ini-nc-knowledge-map__branch::before {
    top: 50%;
    left: -18px;
    width: 18px;
    height: 1px;
  }
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stRadio"] label input[type="radio"] {
  display: none !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stRadio"] div[role="radiogroup"] label:not(:has(input:checked)) {
  background: #f7f8fa !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) {
  border-color: #f51b3f !important;
  background: #f51b3f !important;
  color: #ffffff !important;
  box-shadow: 0 8px 18px rgba(245, 27, 63, 0.18) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) p {
  color: #ffffff !important;
}
.st-key-root_question_map_content [data-testid="stRadio"] label input[type="radio"],
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] label input[type="radio"] {
  display: none !important;
}
.st-key-root_question_map_content [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked),
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) {
  border-color: #f51b3f !important;
  background: #f51b3f !important;
  color: #ffffff !important;
  box-shadow: 0 8px 18px rgba(245, 27, 63, 0.18) !important;
}
.st-key-root_question_map_content [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) p,
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) p {
  color: #ffffff !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  div.stButton > button {
  margin: 7px 0 !important;
  padding: 14px 15px !important;
  font-size: 15px !important;
  border-color: transparent !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
  .ini-nc-qmap-marker {
  min-height: 34px;
  margin: 0;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker) {
  margin: 8px 0 6px !important;
  padding: 0 !important;
  border: 1px solid rgba(226, 232, 240, 0.28) !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
  transition: background 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker):hover {
  border-color: rgba(226, 232, 240, 0.38) !important;
  background: #fafbfc !important;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.12), 0 4px 12px rgba(15, 23, 42, 0.04) !important;
}
div[class*="st-key-qmap_answer_card_"] {
  margin: 8px 0 6px !important;
  padding: 0 !important;
  border: 1px solid rgba(226, 232, 240, 0.28) !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
  transition: background 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
}
div[class*="st-key-qmap_answer_card_"]:hover {
  border-color: rgba(226, 232, 240, 0.38) !important;
  background: #fafbfc !important;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.12), 0 4px 12px rgba(15, 23, 42, 0.04) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker) > div,
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker) .ini_ai_inner,
div[class*="st-key-qmap_answer_card_"] > div,
div[class*="st-key-qmap_answer_card_"] .ini_ai_inner {
  background: transparent !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker) .ini_ai_inner {
  padding: 16px 18px 14px !important;
}
div[class*="st-key-qmap_answer_card_"] [data-testid="stMarkdownContainer"] {
  padding: 14px 16px !important;
  color: #3f4858 !important;
  font-size: 16px !important;
  line-height: 1.6 !important;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker) .ini_ai_inner h4 {
  margin: 0 0 10px !important;
  color: #17211f !important;
  font-size: 14px !important;
  font-weight: 750 !important;
}
div[class*="st-key-qmap_answer_card_"] [data-testid="stMarkdownContainer"] h4 {
  margin: 0 0 8px !important;
  color: #17211f !important;
  font-size: 15px !important;
  font-weight: 650 !important;
}
div[class*="st-key-qmap_answer_card_"] [data-testid="stMarkdownContainer"] p {
  margin: 0 0 10px !important;
}
.ini-nc-qmap-answer-marker {
  display: none !important;
}
.ini_ai_inner {
  background: #ffffff;
  border-radius: 18px;
  padding: 14px 16px 10px;
  animation: fadeIn 0.18s ease;
  line-height: 1.65;
}
.ini_ai_inner ul,
.ini_ai_inner ol {
  padding-left: 22px;
}
.ini_ai_inner li {
  margin-bottom: 6px;
}
@keyframes fadeIn {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: translateY(0); }
}
.ini-topic-profile.ini-nc-intro-panel {
  display: flex;
  min-height: 0;
  flex-direction: column;
  padding-bottom: 18px;
}
.ini-nc-intro-panel .ini-topic-profile__title {
  color: #17211f;
}
.ini-nc-intro-panel .ini-topic-profile__mark {
  display: none;
}
.ini-nc-intro-panel .ini-nc-intro-copy {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
  padding-right: 7px;
}
.ini-nc-intro-panel .ini-nc-intro-copy:has(.ini-nc-intro-more[open]) {
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: #d8dde6 transparent;
}
.ini-nc-intro-more {
  margin-top: 10px;
}
.ini-nc-intro-more > summary {
  display: inline-flex;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: #d91639;
  cursor: pointer;
  font-size: 13px;
  font-weight: 700;
  list-style: none;
}
.ini-nc-intro-more > summary:hover {
  color: #a90f2d;
  text-decoration: underline;
}
.ini-nc-intro-more > summary::-webkit-details-marker {
  display: none;
}
.ini-nc-intro-more__less {
  display: none;
}
.ini-nc-intro-more[open] .ini-nc-intro-more__more {
  display: none;
}
.ini-nc-intro-more[open] .ini-nc-intro-more__less {
  display: inline;
}
.ini-nc-intro-more[open] {
  display: flex;
  flex-direction: column;
}
.ini-nc-intro-more[open] > summary {
  order: 2;
  margin-top: 12px;
}
.ini-nc-intro-more[open] > .ini-nc-intro-more__content {
  order: 1;
}
.ini-nc-intro-more__content {
  padding-top: 12px;
}
.ini-topic-profile__title,
.ini-nc-section-title {
  gap: 0;
  color: #17211f;
}
.ini-topic-profile__mark,
.ini-nc-section-title__mark {
  display: none;
}
.ini-topic-profile:not(.ini-conversation-profile) > .ini-topic-profile__title,
.ini-nc-section-title.ini-nc-qmap-marker {
  gap: 7px;
  align-items: flex-start;
}
.ini-topic-profile:not(.ini-conversation-profile) > .ini-topic-profile__title::before,
.ini-nc-section-title.ini-nc-qmap-marker::before {
  display: block;
  flex: 0 0 20px;
  width: 20px;
  height: 20px;
  margin-top: 3px;
  border: 0;
  border-radius: 0;
  background-color: #f51b3f;
  box-shadow: none;
  content: "";
  -webkit-mask: var(--ini-card-icon) center / 19px 19px no-repeat;
  mask: var(--ini-card-icon) center / 19px 19px no-repeat;
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M4 5h6v6H4zM14 5h6v6h-6zM4 15h6v4H4zM14 15h6v4h-6z'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-prerequisites-panel > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round' d='m4 7 2 2 3-4M11 7h9M4 15l2 2 3-4M11 15h9'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-knowledge-map > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M12 5v5M6 10h12M6 10v4M18 10v4M3.5 14h5v5h-5zM15.5 14h5v5h-5zM9.5 2.5h5v5h-5z'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-intro-panel > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M3.5 5.5c3.7 0 6.1.8 8.5 2.5v11c-2.4-1.7-4.8-2.5-8.5-2.5zM20.5 5.5c-3.7 0-6.1.8-8.5 2.5v11c2.4-1.7 4.8-2.5 8.5-2.5z'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-your-question > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='9' fill='none' stroke='black' stroke-width='1.8'/%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' d='M9.7 9a2.4 2.4 0 1 1 3.2 2.3c-.9.4-.9 1.1-.9 1.7M12 17h.01'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-core-explanation > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M8.5 15.5A6 6 0 1 1 15.5 15.5c-.8.6-1.2 1.3-1.3 2.2H9.8c-.1-.9-.5-1.6-1.3-2.2ZM9.5 21h5M9.8 18h4.4'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-learning-loop > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M20 7v5h-5M4 17v-5h5M6.1 9a7 7 0 0 1 11.7-2L20 9M4 15l2.2 2a7 7 0 0 0 11.7-2'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-learning-paths > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round' d='M12 19v-6.5M12 12.5 6.5 7M12 12.5 17.5 7'/%3E%3Ccircle cx='12' cy='19' r='2.1' fill='black'/%3E%3Ccircle cx='6.5' cy='7' r='2.1' fill='black'/%3E%3Ccircle cx='17.5' cy='7' r='2.1' fill='black'/%3E%3C/svg%3E");
}
.ini-topic-profile.ini-nc-continue-journey > .ini-topic-profile__title::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='9' fill='none' stroke='black' stroke-width='1.8'/%3E%3Cpath fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='m15.5 8.5-2.1 4.9-4.9 2.1 2.1-4.9z'/%3E%3C/svg%3E");
}
.ini-nc-section-title.ini-nc-qmap-marker::before {
  --ini-card-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='2.5' fill='none' stroke='black' stroke-width='1.8'/%3E%3Ccircle cx='5' cy='6' r='2' fill='none' stroke='black' stroke-width='1.8'/%3E%3Ccircle cx='19' cy='6' r='2' fill='none' stroke='black' stroke-width='1.8'/%3E%3Ccircle cx='5' cy='18' r='2' fill='none' stroke='black' stroke-width='1.8'/%3E%3Ccircle cx='19' cy='18' r='2' fill='none' stroke='black' stroke-width='1.8'/%3E%3Cpath fill='none' stroke='black' stroke-width='1.6' d='m6.5 7.4 3.6 3M17.5 7.4l-3.6 3M6.5 16.6l3.6-3M17.5 16.6l-3.6-3'/%3E%3C/svg%3E");
}
.ini-nc-section-title {
  width: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
}
div[class*="st-key-nc_intro_more_button_"] {
  position: relative;
  z-index: 1;
  width: fit-content;
  margin: -54px 0 18px 18px;
}
div[class*="st-key-nc_intro_more_button_"] button {
  min-height: 0 !important;
  padding: 2px 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  color: #d91639 !important;
  font-size: 13px !important;
  font-weight: 700 !important;
  box-shadow: none !important;
}
div[class*="st-key-nc_intro_more_button_"] button:hover {
  color: #a90f2d !important;
  text-decoration: underline;
}
.ini-nc-map-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 10px 0 16px;
}
.ini-nc-map-tab {
  display: inline-flex;
  align-items: center;
  min-height: 32px;
  padding: 7px 13px;
  border-radius: 999px;
  background: #f4f2f8;
  color: #283041;
  font-size: 12px;
  font-weight: 750;
}
.ini-nc-map-tab:first-child {
  background: linear-gradient(135deg, #f51b3f 0%, #6d35ff 100%);
  color: #ffffff;
  box-shadow: 0 8px 20px rgba(245, 27, 63, 0.2);
}
[data-testid="stRadio"] div[role="radiogroup"] {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
[data-testid="stRadio"] div[role="radiogroup"] label {
  min-height: 34px;
  margin: 0 !important;
  padding: 8px 14px !important;
  border: 1px solid #eceef4;
  border-radius: 999px;
  background: #f7f6fb;
  color: #283041;
  font-size: 12px;
  font-weight: 800;
  transition: background 120ms ease, color 120ms ease, border-color 120ms ease,
    box-shadow 120ms ease;
}
[data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) {
  border-color: transparent;
  background: linear-gradient(135deg, #f51b3f 0%, #6d35ff 100%);
  color: #ffffff;
  box-shadow: 0 8px 20px rgba(245, 27, 63, 0.18);
}
[data-testid="stRadio"] div[role="radiogroup"] label > div:first-child {
  display: none !important;
}
[data-testid="stRadio"] div[role="radiogroup"] label p {
  margin: 0 !important;
  font-size: 12px !important;
  font-weight: 800 !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"])
  [data-testid="stToggle"] label {
  gap: 8px !important;
  color: #667085 !important;
  font-size: 12px !important;
  font-weight: 750 !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"])
  [data-testid="stToggle"] p {
  font-size: 12px !important;
  font-weight: 750 !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"])
  [data-testid="stToggle"] button[role="switch"][aria-checked="true"] {
  background: #16a34a !important;
}
a.ini_nc_followup_link {
  display: inline-flex !important;
  align-items: center;
  margin: 6px 7px 6px 0 !important;
  padding: 10px 14px !important;
  border: 1px solid #eceef4 !important;
  border-radius: 999px !important;
  background: #f7f6fb !important;
  color: #172033 !important;
  font-size: 13px !important;
  font-weight: 700 !important;
  line-height: 1.25 !important;
  text-decoration: none !important;
  box-shadow: 0 7px 18px rgba(15, 23, 42, 0.045) !important;
}
a.ini_nc_followup_link:hover {
  border-color: #ffc8d3 !important;
  background: #fff1f4 !important;
  color: #f51b3f !important;
}
div[class*="st-key-ini_qi_card_"] {
  width: fit-content !important;
  min-width: 0 !important;
  max-width: 100% !important;
  margin: 4px 0 !important;
  padding: 0 !important;
  border: 1px solid rgba(15, 23, 42, 0.055) !important;
  border-radius: 11px !important;
  background: #ffffff !important;
  box-shadow: 0 8px 20px rgba(15, 23, 42, 0.055), 0 2px 7px rgba(15, 23, 42, 0.025) !important;
  transition: background 140ms ease, border-color 140ms ease, box-shadow 140ms ease !important;
}
div[class*="st-key-ini_qi_panel_"] {
  width: 100% !important;
  max-width: 100% !important;
  margin: 14px 0 8px !important;
  padding: 12px 14px 14px !important;
  border: 1px solid rgba(226, 232, 240, 0.34) !important;
  border-radius: 16px !important;
  background: rgba(248, 250, 252, 0.42) !important;
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.045) !important;
}
div[class*="st-key-ini_qi_panel_"] > div {
  background: transparent !important;
}
/* Later IA responses use the same secondary question surface as the first IA. */
div[class*="st-key-ini_qi_panel_"] div[data-testid="stToggle"] {
  margin: 0 0 2px auto !important;
  width: max-content !important;
}
div[class*="st-key-ini_qi_panel_"] div[data-testid="stToggle"] p {
  color: #4b5563 !important;
  font-size: 13px !important;
}
div[class*="_answer_tabs"] [data-testid="stTabContent"] {
  padding: 14px 5px 4px !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] {
  color: #30394a !important;
  font-size: 16px !important;
  line-height: 1.72 !important;
  text-align: left !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] p {
  margin: 0 0 1em !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] p:last-child {
  margin-bottom: 0 !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] ul,
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] ol {
  margin: 0.45em 0 1em !important;
  padding-left: 1.55rem !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] li {
  margin: 0.32em 0 !important;
  padding-left: 0.22rem !important;
}
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] li > ul,
div[class*="_answer_tabs"] [data-testid="stMarkdownContainer"] li > ol {
  margin: 0.3em 0 0.55em !important;
  padding-left: 1.35rem !important;
}
.st-key-root_response_card:has(.ini-layered-answer-surface) {
  width: min(1180px, 100%) !important;
  margin: 0 !important;
  padding: 18px !important;
  border: 0 !important;
  border-radius: 20px !important;
  background: #ffffff !important;
  box-shadow: 0 14px 34px rgba(15, 23, 42, 0.045) !important;
}
div[class*="st-key-branch_response_card_"]:not([class*="_row"]):not([class*="_clarification_cta_"]):not([class*="_answer_tabs"]):not([class*="_open_knowledge_structure"]):not([class*="_question_intelligence_hide_answers"]):has(.ini-layered-answer-surface) {
  width: min(1180px, 100%) !important;
  margin: 0 !important;
  padding: 18px !important;
  border: 0 !important;
  border-radius: 20px !important;
  background: #ffffff !important;
  box-shadow: 0 14px 34px rgba(15, 23, 42, 0.045) !important;
}
/* Nested branch controls contain the response-card key in their generated class
   names. Keep them from inheriting the outer primary-card treatment. */
div[class*="st-key-branch_response_card_"][class*="_answer_tabs"] {
  width: 100% !important;
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
div[class*="st-key-branch_response_card_"][class*="_open_knowledge_structure"] {
  width: max-content !important;
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
div[class*="st-key-branch_response_card_"][class*="_question_intelligence_hide_answers"] {
  width: max-content !important;
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
.ini-layered-answer-surface {
  display: none;
}
div[class*="_open_knowledge_structure"] {
  margin-top: 6px !important;
}
div[class*="_open_knowledge_structure"] button {
  min-height: 28px !important;
  padding: 2px 0 !important;
  border: 1px solid transparent !important;
  border-radius: 0 !important;
  background: transparent !important;
  color: #475569 !important;
  box-shadow: none !important;
  transition: background 140ms ease, color 140ms ease !important;
}
div[class*="_open_knowledge_structure"] button p {
  font-size: 12.5px !important;
  font-weight: 500 !important;
  letter-spacing: 0 !important;
  text-decoration: underline;
  text-decoration-color: transparent;
  text-underline-offset: 4px;
  transition: text-decoration-color 140ms ease;
}
div[class*="_open_knowledge_structure"] button:hover {
  border-color: transparent !important;
  background: transparent !important;
  color: #111827 !important;
}
div[class*="_open_knowledge_structure"] button:hover p {
  text-decoration-color: #cbd5e1;
}
div[class*="_open_knowledge_structure"] button:active {
  background: transparent !important;
  color: #0f172a !important;
}
div[class*="st-key-ini_qi_card_"]:has(div[data-testid="stButton"] > button:hover) {
  border-color: rgba(226, 232, 240, 0.38) !important;
  background: #fafbfc !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
}
div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] {
  width: fit-content !important;
  min-width: 0 !important;
  max-width: 100% !important;
}
div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button {
  display: flex !important;
  width: fit-content !important;
  min-width: 0 !important;
  height: auto !important;
  max-width: 100% !important;
  min-height: 0 !important;
  align-items: flex-start !important;
  justify-content: flex-start !important;
  text-align: left !important;
  padding: 8px 11px !important;
  border: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  color: #172033 !important;
}
div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button p {
  display: block !important;
  width: auto !important;
  max-width: 100% !important;
  margin: 0 !important;
  text-align: left !important;
  white-space: normal !important;
  word-break: normal !important;
  overflow-wrap: anywhere !important;
  word-spacing: normal !important;
  letter-spacing: normal !important;
  line-height: 1.4 !important;
}
div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button > div,
div[class*="st-key-ini_qi_card_"] [data-testid="stMarkdownContainer"] {
  min-width: 0 !important;
  max-width: 100% !important;
  white-space: normal !important;
  overflow-wrap: anywhere !important;
}
div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button:hover {
  color: #172033 !important;
  background: transparent !important;
}
div[class*="st-key-ini_qi_answer_card_"] {
  width: 100% !important;
  max-width: 100% !important;
  margin: 4px 0 9px !important;
  padding: 0 !important;
  min-width: 0 !important;
  border: 1px solid rgba(226, 232, 240, 0.28) !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
  transition: background 140ms ease, border-color 140ms ease, box-shadow 140ms ease !important;
}
div[class*="st-key-ini_qi_answer_card_"]:hover {
  border-color: rgba(226, 232, 240, 0.38) !important;
  background: #fafbfc !important;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.12), 0 4px 12px rgba(15, 23, 42, 0.04) !important;
}
div[class*="st-key-ini_qi_answer_card_"] > div {
  background: transparent !important;
}
div[class*="st-key-ini_qi_answer_card_"] [data-testid="stMarkdownContainer"] {
  min-width: 0 !important;
  padding: 14px 16px !important;
  color: #3f4858 !important;
  font-size: 16px !important;
  line-height: 1.6 !important;
}
div[class*="st-key-ini_qi_answer_card_"] [data-testid="stMarkdownContainer"] p {
  margin: 0 0 10px !important;
  max-width: 100% !important;
  overflow-wrap: break-word !important;
}
@media (max-width: 760px) {
  div[class*="st-key-ini_qi_card_"],
  div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"],
  div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button {
    width: 100% !important;
  }
  div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button p {
    width: auto !important;
    white-space: normal !important;
    overflow-wrap: break-word !important;
  }
}
div[class*="st-key-ini_qi_more_"] div[data-testid="stButton"] > button {
  min-height: 0 !important;
  justify-content: flex-start !important;
  padding: 4px 2px !important;
  border: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  color: #667085 !important;
  font-weight: 600 !important;
}
div[class*="st-key-ini_qi_more_"] div[data-testid="stButton"] > button:hover {
  color: #f51b3f !important;
  text-decoration: underline;
}
div[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"]) {
  background: linear-gradient(145deg, #ffffff 0%, #fbfcff 70%, #faf8ff 100%) !important;
}
.st-key-root_question_map_panel div.stButton > button,
div[class*="st-key-branch_question_map_panel_"] div.stButton > button {
  padding: 13px 15px !important;
  border-color: transparent !important;
  border-radius: 14px !important;
  background: #ffffff !important;
  box-shadow: 0 15px 38px rgba(15, 23, 42, 0.10), 0 3px 10px rgba(15, 23, 42, 0.035) !important;
}
.st-key-root_question_map_panel div.stButton > button:hover,
div[class*="st-key-branch_question_map_panel_"] div.stButton > button:hover {
  border-color: transparent !important;
  background: #f8fafc !important;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.12), 0 4px 12px rgba(15, 23, 42, 0.04) !important;
}
div[class*="st-key-direct_answer_qmap_"] {
  margin: 8px 0 10px !important;
  padding: 7px !important;
  border: 1px solid rgba(245, 27, 63, 0.32) !important;
  border-radius: 16px !important;
  background: linear-gradient(135deg, rgba(255, 246, 248, 0.96), rgba(255, 255, 255, 0.98)) !important;
  box-shadow: 0 12px 30px rgba(245, 27, 63, 0.09) !important;
}
div[class*="st-key-direct_answer_qmap_"] .ini-qmap-direct-answer-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 1px 7px 3px;
  color: #b31231;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.01em;
}
div[class*="st-key-direct_answer_qmap_"] .ini-qmap-direct-answer-label::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #f51b3f;
  box-shadow: 0 0 0 4px rgba(245, 27, 63, 0.08);
}
div[class*="st-key-direct_answer_qmap_"] div.stButton > button {
  margin: 0 !important;
  border: 1px solid rgba(245, 27, 63, 0.22) !important;
  background: #ffffff !important;
  box-shadow: 0 8px 20px rgba(15, 23, 42, 0.07) !important;
}
div[class*="st-key-direct_answer_qmap_"] div.stButton > button:hover {
  border-color: rgba(245, 27, 63, 0.42) !important;
  background: #fffafb !important;
  box-shadow: 0 11px 25px rgba(245, 27, 63, 0.11) !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] {
  --ini-direct-tail-left: 38px;
  position: relative !important;
  width: fit-content !important;
  max-width: min(100%, 560px) !important;
  margin: 3px 0 18px 8px !important;
  padding: 9px 38px 9px 13px !important;
  border: 1px solid rgba(28, 36, 52, 0.14) !important;
  border-radius: 18px 18px 18px 6px !important;
  background: rgba(255, 255, 255, 0.985) !important;
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.105), 0 2px 7px rgba(245, 27, 63, 0.06) !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"]::before,
div[class*="st-key-direct_answer_notice_"][class*="_tail_"]::after {
  content: "";
  position: absolute;
  pointer-events: none;
  transform: rotate(45deg);
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"]::before {
  left: var(--ini-direct-tail-left);
  bottom: -9px;
  width: 17px;
  height: 17px;
  border-right: 1px solid rgba(28, 36, 52, 0.14);
  border-bottom: 1px solid rgba(28, 36, 52, 0.14);
  background: #ffffff;
  box-shadow: 4px 4px 9px rgba(15, 23, 42, 0.045);
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"]::after {
  left: calc(var(--ini-direct-tail-left) - 1px);
  bottom: -2px;
  width: 19px;
  height: 10px;
  background: #ffffff;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_1"] { --ini-direct-tail-left: 132px; }
div[class*="st-key-direct_answer_notice_"][class*="_tail_2"] { --ini-direct-tail-left: 244px; }
div[class*="st-key-direct_answer_notice_"][class*="_tail_3"] { --ini-direct-tail-left: 356px; }
div[class*="st-key-direct_answer_notice_"][class*="_tail_4"],
div[class*="st-key-direct_answer_notice_"][class*="_tail_5"],
div[class*="st-key-direct_answer_notice_"][class*="_tail_6"] { --ini-direct-tail-left: 456px; }
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] > div {
  position: relative;
  z-index: 1;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] .ini-qmap-direct-notice-title {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  color: #1b2230;
  font-size: 12.5px;
  font-weight: 620;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] .ini-qmap-direct-notice-title::before {
  content: "";
  width: 6px;
  height: 6px;
  margin-right: 7px;
  border-radius: 50%;
  background: #f51b3f;
  box-shadow: 0 0 0 4px rgba(245, 27, 63, 0.075);
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] div.stButton > button {
  width: auto !important;
  min-height: 28px !important;
  margin: 0 !important;
  padding: 4px 9px !important;
  border: 0 !important;
  border-radius: 999px !important;
  background: rgba(245, 27, 63, 0.065) !important;
  box-shadow: none !important;
  color: #bc1734 !important;
  font-size: 11px !important;
  font-weight: 650 !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] div.stButton > button:hover {
  background: rgba(245, 27, 63, 0.12) !important;
  transform: none !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] [class*="st-key-direct_answer_notice_close_"] {
  position: absolute !important;
  top: 6px !important;
  right: 7px !important;
  z-index: 4 !important;
  width: 24px !important;
  height: 24px !important;
  flex: 0 0 24px !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] [class*="st-key-direct_answer_notice_close_"] div.stButton,
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] [class*="st-key-direct_answer_notice_close_"] div.stButton > button {
  width: 24px !important;
  min-width: 24px !important;
  height: 24px !important;
  min-height: 24px !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] [class*="st-key-direct_answer_notice_close_"] div.stButton > button {
  padding: 2px !important;
  border: 0 !important;
  background: transparent !important;
  color: #7b8493 !important;
  font-size: 15px !important;
  box-shadow: none !important;
}
div[class*="st-key-direct_answer_notice_"][class*="_tail_"] [class*="st-key-direct_answer_notice_close_"] button[kind="secondary"] {
  width: 24px !important;
  min-width: 24px !important;
  max-width: 24px !important;
}
@media (max-width: 700px) {
  div[class*="st-key-direct_answer_notice_"][class*="_tail_"] {
    --ini-direct-tail-left: 24px !important;
    width: calc(100% - 16px) !important;
    max-width: calc(100% - 16px) !important;
    align-items: flex-start !important;
    gap: 6px !important;
  }
  div[class*="st-key-direct_answer_notice_"][class*="_tail_"] .ini-qmap-direct-notice-title {
    width: 100%;
  }
}
@keyframes ini-direct-answer-nudge {
  0%, 64%, 74%, 84%, 100% { transform: translateY(0) scale(1); }
  68% { transform: translateY(-3px) scale(1.025); }
  78% { transform: translateY(-2px) scale(1.012); }
}
div[class*="st-key-direct_answer_pointer_row_"] {
  position: relative !important;
  z-index: 40 !important;
  height: 0 !important;
  min-height: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  overflow: visible !important;
}
div[class*="st-key-direct_answer_pointer_row_"] [data-testid="stHorizontalBlock"] {
  display: contents !important;
  overflow: visible !important;
}
div[class*="st-key-direct_answer_pointer_row_"] > [data-testid="stLayoutWrapper"],
div[class*="st-key-direct_answer_pointer_row_"] [data-testid="stHorizontalBlock"]
  > div[data-testid="stColumn"],
div[class*="st-key-direct_answer_pointer_row_"] [data-testid="stHorizontalBlock"]
  > div[data-testid="stColumn"] > [data-testid="stVerticalBlock"] {
  display: contents !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"] div[role="radiogroup"],
div[class*="st-key-branch_question_map_panel_"]
  [data-testid="stRadio"] div[role="radiogroup"] {
  display: grid !important;
  grid-template-columns: repeat(7, minmax(0, 1fr)) !important;
  gap: 8px !important;
}
/* Keep the header toggle away from the hosted iframe's clipped right edge. */
.st-key-root_qmap_header,
div[class*="st-key-branch_qmap_header_"] {
  padding-right: 56px !important;
  box-sizing: border-box !important;
}
@media (max-width: 700px) {
  .st-key-root_qmap_header,
  div[class*="st-key-branch_qmap_header_"] {
    padding-right: 12px !important;
  }
}
.st-key-root_question_map_panel [data-testid="stRadio"] div[role="radiogroup"] label,
div[class*="st-key-branch_question_map_panel_"]
  [data-testid="stRadio"] div[role="radiogroup"] label {
  width: 100% !important;
  min-width: 0 !important;
  justify-content: center !important;
  padding-inline: 7px !important;
  text-align: center !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"]
  div[role="radiogroup"] label > div,
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"]
  div[role="radiogroup"] label > div {
  justify-content: center !important;
  text-align: center !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"]
  div[role="radiogroup"] label > div > div,
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"]
  div[role="radiogroup"] label > div > div {
  width: 100% !important;
  justify-content: center !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"]
  div[role="radiogroup"] label p,
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"]
  div[role="radiogroup"] label p {
  white-space: nowrap !important;
  overflow-wrap: normal !important;
  word-break: normal !important;
}
div[class*="st-key-direct_answer_pointer_stage_"] {
  position: fixed !important;
  left: var(--ini-direct-pointer-left, 0px) !important;
  top: var(--ini-direct-pointer-top, 0px) !important;
  transform: translate(-50%, calc(-100% - 10px)) !important;
  z-index: 42 !important;
  overflow: visible !important;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton,
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button {
  overflow: visible !important;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button,
div[class*="st-key-direct_answer_pointer_stage_"] button[kind="secondary"] {
  position: relative !important;
  width: max-content !important;
  min-width: 116px !important;
  max-width: none !important;
  min-height: 34px !important;
  margin: 0 !important;
  padding: 6px 7px !important;
  border: 1.5px solid rgba(245, 27, 63, 0.72) !important;
  border-radius: 999px !important;
  background: #ffffff !important;
  box-shadow: 0 7px 18px rgba(15, 23, 42, 0.10) !important;
  color: #171d2a !important;
  font-size: 11px !important;
  font-weight: 650 !important;
  line-height: 1 !important;
  white-space: nowrap !important;
  overflow: visible !important;
  animation: ini-direct-answer-nudge 5.8s ease-in-out infinite !important;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button p {
  width: auto !important;
  max-width: none !important;
  white-space: nowrap !important;
  overflow: visible !important;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button::before {
  content: "";
  position: absolute;
  left: 50%;
  bottom: -12px;
  width: 0;
  height: 0;
  border-left: 8px solid transparent;
  border-right: 8px solid transparent;
  border-top: 12px solid rgba(245, 27, 63, 0.72);
  transform: translateX(-50%);
  z-index: 2;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button::after {
  content: "";
  position: absolute;
  left: 50%;
  bottom: -9px;
  width: 0;
  height: 0;
  border-left: 6px solid transparent;
  border-right: 6px solid transparent;
  border-top: 9px solid #ffffff;
  transform: translateX(-50%);
  z-index: 3;
}
div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button:hover {
  border-color: #f51b3f !important;
  background: #fffafb !important;
  box-shadow: 0 9px 22px rgba(245, 27, 63, 0.13) !important;
}
@media (prefers-reduced-motion: reduce) {
  div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button {
    animation: none !important;
  }
}
@media (max-width: 1600px) {
  .st-key-root_question_map_panel [data-testid="stRadio"],
  div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"] {
    width: 100% !important;
    overflow: visible !important;
  }
  .st-key-root_question_map_panel [data-testid="stRadio"] div[role="radiogroup"],
  div[class*="st-key-branch_question_map_panel_"]
    [data-testid="stRadio"] div[role="radiogroup"] {
    display: flex !important;
    min-width: 0 !important;
    flex-wrap: wrap !important;
    align-items: center !important;
    justify-content: flex-start !important;
    gap: 8px !important;
  }
  .st-key-root_question_map_panel [data-testid="stRadio"]
    div[role="radiogroup"] label,
  div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"]
    div[role="radiogroup"] label {
    width: auto !important;
    min-width: max-content !important;
    flex: 0 0 auto !important;
    height: 40px !important;
    min-height: 40px !important;
    padding: 8px 12px !important;
  }
  .st-key-root_question_map_panel [data-testid="stRadio"]
    div[role="radiogroup"] label p,
  div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"]
    div[role="radiogroup"] label p {
    width: auto !important;
    white-space: nowrap !important;
    overflow-wrap: normal !important;
    word-break: normal !important;
  }
  div[class*="st-key-direct_answer_pointer_row_"] {
    min-width: 0 !important;
  }
  div[class*="st-key-direct_answer_pointer_row_"] [data-testid="stHorizontalBlock"] {
    right: 0 !important;
  }
  div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button,
  div[class*="st-key-direct_answer_pointer_stage_"] button[kind="secondary"] {
    font-size: 10px !important;
  }
}
@media (max-width: 700px) {
  div[class*="st-key-direct_answer_pointer_row_"] {
    height: 42px !important;
    min-height: 42px !important;
    margin: 0 !important;
  }
  div[class*="st-key-direct_answer_pointer_stage_"] {
    width: 116px !important;
    min-width: 116px !important;
    overflow: visible !important;
  }
  div[class*="st-key-direct_answer_pointer_stage_"] div.stButton,
  div[class*="st-key-direct_answer_pointer_stage_"] div.stButton button {
    display: flex !important;
    width: 116px !important;
    min-width: 116px !important;
    overflow: visible !important;
  }
}
.st-key-root_question_map_content [data-testid="stRadio"] label[data-testid="stRadioOption"] > span:has(input[type="radio"]),
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] label[data-testid="stRadioOption"] > span:has(input[type="radio"]) {
  display: none !important;
}
.st-key-root_question_map_content [data-testid="stRadio"] label[data-selected="true"],
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] label[data-selected="true"] {
  border-color: #f51b3f !important;
  background: #f51b3f !important;
  color: #ffffff !important;
  box-shadow: 0 8px 18px rgba(245, 27, 63, 0.18) !important;
}
.st-key-root_question_map_content [data-testid="stRadio"] label[data-selected="true"] p,
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadio"] label[data-selected="true"] p {
  color: #ffffff !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"] label[data-testid="stRadioOption"] > span:has(input[type="radio"]),
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"] label[data-testid="stRadioOption"] > span:has(input[type="radio"]) {
  display: none !important;
}
/* Streamlit 1.5x exposes the option row as stRadioGroup rather than a
   role=radiogroup element. Keep Question Map pills readable across both DOMs. */
.st-key-root_question_map_content [data-testid="stRadioGroup"],
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"],
.st-key-root_question_map_panel [data-testid="stRadioGroup"],
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] {
  display: flex !important;
  width: 100% !important;
  max-width: 100% !important;
  min-width: 0 !important;
  flex-wrap: wrap !important;
  align-items: center !important;
  justify-content: flex-start !important;
  gap: 8px !important;
}
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"],
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"],
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"],
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] {
  display: block !important;
  width: auto !important;
  min-width: max-content !important;
  flex: 0 0 auto !important;
  height: 40px !important;
  min-height: 40px !important;
  padding: 8px 12px !important;
  text-align: center !important;
}
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:has([data-testid="stMarkdownContainer"]),
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:has([data-testid="stMarkdownContainer"]),
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:has([data-testid="stMarkdownContainer"]),
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:has([data-testid="stMarkdownContainer"]),
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] [data-testid="stMarkdownContainer"],
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] [data-testid="stMarkdownContainer"],
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] [data-testid="stMarkdownContainer"],
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] [data-testid="stMarkdownContainer"] {
  display: flex !important;
  width: auto !important;
  align-items: center !important;
  justify-content: center !important;
}
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] p,
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] p,
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] p,
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] p {
  display: block !important;
  width: auto !important;
  min-width: max-content !important;
  margin: 0 !important;
  white-space: nowrap !important;
  overflow-wrap: normal !important;
  word-break: normal !important;
}
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] div:has(> [data-testid="stMarkdownContainer"]) > div:not([data-testid="stMarkdownContainer"]),
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] div:has(> [data-testid="stMarkdownContainer"]) > div:not([data-testid="stMarkdownContainer"]),
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] div:has(> [data-testid="stMarkdownContainer"]) > div:not([data-testid="stMarkdownContainer"]),
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] div:has(> [data-testid="stMarkdownContainer"]) > div:not([data-testid="stMarkdownContainer"]) {
  display: none !important;
}
.st-key-root_question_map_content [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:first-child:not(:has([data-testid="stMarkdownContainer"])),
div[class*="st-key-branch_question_map_content_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:first-child:not(:has([data-testid="stMarkdownContainer"])),
.st-key-root_question_map_panel [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:first-child:not(:has([data-testid="stMarkdownContainer"])),
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div:first-child:not(:has([data-testid="stMarkdownContainer"])) {
  display: none !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"] label[data-selected="true"],
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"] label[data-selected="true"] {
  border-color: #f51b3f !important;
  background: #f51b3f !important;
  color: #ffffff !important;
  box-shadow: 0 8px 18px rgba(245, 27, 63, 0.18) !important;
}
.st-key-root_question_map_panel [data-testid="stRadio"] label[data-selected="true"] p,
div[class*="st-key-branch_question_map_panel_"] [data-testid="stRadio"] label[data-selected="true"] p {
  color: #ffffff !important;
}

</style>
"""

init_db()

st.markdown(CSS, unsafe_allow_html=True)

# Load external styles.css (safe addition)
try:
    css_path = Path(__file__).parent / "styles.css"

    if css_path.exists():
        with open(css_path, "r", encoding="utf-8") as f:
            st.markdown(
                f"<style>{f.read()}</style>",
                unsafe_allow_html=True,
            )
except Exception:
    pass




# =========================
# Helpers
# =========================
def _user_now() -> datetime:
    try:
        timezone_offset = st.context.timezone_offset
    except Exception:
        timezone_offset = None
    return browser_local_now(timezone_offset)


def now_label() -> str:
    return _user_now().strftime("%a, %b %d • %I:%M %p")


def new_msg_id(prefix: str) -> str:
    return f"{prefix}-{time.time_ns()}"


def clock_parts() -> Dict[str, str]:
    now = _user_now()
    t = now.strftime("%I:%M").lstrip("0") or now.strftime("%I:%M")
    full_date = f"{now.strftime('%b')} {now.day}, {now.year}"
    return {
        "time": t, "ampm": now.strftime("%p"), "date": full_date,
        "dow": now.strftime("%a"),
        # Use the same minute-resolution timestamp as the digital display.
        "hour_angle": f"{(now.hour % 12) * 30 + now.minute * 0.5:g}",
        "minute_angle": f"{now.minute * 6:g}",
    }


def normalize_mojibake(s: str) -> str:
    if not s:
        return s
    replacements = {
        "â€”": "—", "â€“": "–", "â€™": "’", "â€œ": "“", "â€": "”", "â€¦": "…",
        "Â·": "·", "Â": "",
        "â": "—", "â": "–", "â": "’", "â": "“", "â": "”", "â¦": "…",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    return s


def normalize_whitespace_for_readability(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text or ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"\n[ \t]+\n", "\n\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    s = re.sub(r"(?m)^\s*\d+\.\s*[A-Za-z]?\s*$\n?", "", s)
    return s.strip()


def session_title_for_sidebar(sess: Dict[str, Any]) -> str:
    first = (sess.get("last_prompt") or sess.get("title") or "Session").strip()
    kw = (first.split()[0] if first else "Session").strip().strip(".,:;!?").upper()
    created = sess.get("created") or _user_now().strftime("%b %d.%Y")
    return f"{kw}.{created}"


def needs_continue_flag(msg: Dict[str, Any]) -> bool:
    return bool(msg.get("incomplete"))


def mode_label(mode: str) -> str:
    m = (mode or "").strip().lower()
    if m == "high":
        return "Overview"
    if m in {"quiz", "quiz_grade"}:
        return "Quiz"
    return "Deep"


def _strip_duplicate_chunk_prefix(chunk: str) -> str:
    if not chunk:
        return chunk

    lines = chunk.splitlines()

    while lines and not lines[0].strip():
        lines.pop(0)

    bad_first_lines = {
        "definition",
        "definition —",
        "definition -",
        "overview",
        "introduction",
        "core mechanism",
        "why rag matters",
        "next steps",
    }

    changed = True
    while changed and lines:
        changed = False
        first = lines[0].strip().strip(":").lower()
        for bad in bad_first_lines:
            if first.startswith(bad):
                lines.pop(0)
                changed = True
                break
        while lines and not lines[0].strip():
            lines.pop(0)

    return "\n".join(lines).strip()


def truncate_session_text(text: str, max_chars: int = 28) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= max_chars:
        return s
    return s[:max_chars].rstrip() + "..."


def _format_short_mmdd(created_at: str) -> str:
    s = (created_at or "").strip()
    if not s:
        return ""

    for fmt in ("%b %d.%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%m/%d")
        except Exception:
            pass

    return ""


def _format_sidebar_date(created_at: str) -> str:
    """Human-readable date used by the mockup-style sidebar rows."""
    s = (created_at or "").strip()
    if not s:
        return ""

    for fmt in ("%b %d.%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            return f"{dt.strftime('%b')} {dt.day}, {dt.year}"
        except Exception:
            pass

    return ""


def _query_href(**updates: Optional[str]) -> str:
    params: Dict[str, str] = {}
    for key, value in st.query_params.items():
        if key == "visitor" and google_signin_enabled:
            continue
        if isinstance(value, list):
            if value:
                params[key] = str(value[-1])
        elif value is not None:
            params[key] = str(value)

    for key, value in updates.items():
        if value is None or str(value).strip() == "":
            params.pop(key, None)
        else:
            params[key] = str(value)

    return "?" + urlencode(params)


def _private_href(**params: Optional[str]) -> str:
    values: Dict[str, str] = {} if google_signin_enabled else {"visitor": st.session_state.visitor_id}
    for key, value in params.items():
        if key == "visitor":
            continue
        if value is not None and str(value).strip():
            values[key] = str(value)
    return "?" + urlencode(values)


def _reset_query_to_page(page: str) -> None:
    st.query_params.clear()
    if not google_signin_enabled:
        st.query_params["visitor"] = st.session_state.visitor_id
    st.query_params["page"] = page


def _chat_popup_href(sid: str) -> str:
    return _query_href(popup_chat_sid=sid)


def _chat_root_href(sid: str) -> str:
    return _private_href(page="chat", chat_sid=sid)

def _chat_root_view_href(sid: str) -> str:
    return _private_href(page="chat", chat_sid=sid, chat_root="1")



def _chat_branch_href(sid: Optional[str], question: str) -> str:
    if sid:
        return _private_href(page="chat", chat_sid=sid, chat_q=question)
    return _private_href(page="chat", chat_q=question)


def _learn_session_href(sid: str) -> str:
    return _private_href(page="learn", learn_sid=sid)


def _learn_branch_href(sid: Optional[str], question: str) -> str:
    if sid:
        return _private_href(page="learn", learn_sid=sid, learn_q=question)
    return _private_href(page="learn", learn_q=question)


def _chat_rename_href(sid: str) -> str:
    return _private_href(
        page="chat",
        session_action="rename",
        session_sid=sid,
    )


def _chat_delete_href(sid: str) -> str:
    return _private_href(
        page="chat",
        session_action="delete",
        session_sid=sid,
    )


def _learn_rename_href(sid: str) -> str:
    return _private_href(
        page="learn",
        session_action="rename",
        session_sid=sid,
    )


def _learn_delete_href(sid: str) -> str:
    return _private_href(
        page="learn",
        session_action="delete",
        session_sid=sid,
    )



def clean_followup_text(text: str) -> str:
    s = (text or "").strip()

    # remove numbering already supplied by backend
    s = re.sub(r"^\(?\d+\)?[.)]?\s*", "", s)
    s = re.sub(r"^[•\-*]\s*", "", s)

    # remove wrapping quotes
    s = s.strip('"').strip("'")

    # collapse duplicate spaces
    s = re.sub(r"\s+", " ", s)

    return s.strip()


def render_followup_links(
    page: str,
    followups: list[str],
    sid: Optional[str] = None,
    target: Optional[str] = None,
) -> None:
    cleaned: list[str] = []
    seen = set()

    for fu in followups or []:
        item = clean_followup_text(fu)
        key = re.sub(r"\s+", " ", item.lower()).strip()
        if item and key not in seen:
            seen.add(key)
            cleaned.append(item)

    if not cleaned:
        return

    if target is None:
        target = "_blank" if page == "chat" else "_self"

    for idx, fu in enumerate(cleaned, start=1):
        if page == "chat":
            href = _chat_branch_href(sid, fu)
        else:
            href = _learn_branch_href(sid, fu)

        st.markdown(
            f'<a class="ini_plain_link" '
            f'href="{href}" '
            f'target="{target}" '
            f'style="display:block; cursor:pointer; color:#2563eb !important; margin:8px 0;">'
            f'{idx}. {fu} ↗'
            f'</a>',
            unsafe_allow_html=True,
        )


def render_followup_links(
    page: str,
    followups: list[str],
    sid: Optional[str] = None,
    target: Optional[str] = None,
) -> None:
    cleaned: list[str] = []
    seen = set()

    for fu in followups or []:
        item = clean_followup_text(fu)
        key = re.sub(r"\s+", " ", item.lower()).strip()
        if item and key not in seen:
            seen.add(key)
            cleaned.append(item)

    if not cleaned:
        return

    if target is None:
        target = "_blank" if page == "chat" else "_self"

    for idx, fu in enumerate(cleaned, start=1):
        href = _chat_branch_href(sid, fu) if page == "chat" else _learn_branch_href(sid, fu)
        link_class = "ini_plain_link ini_nc_followup_link" if page == "chat" else "ini_plain_link"
        link_style = (
            "cursor:pointer;"
            if page == "chat"
            else "display:block; cursor:pointer; color:#2563eb !important; margin:8px 0;"
        )
        st.markdown(
            f'<a class="{link_class}" href="{href}" target="{target}" '
            f'style="{link_style}">{idx}. {fu} &rarr;</a>',
            unsafe_allow_html=True,
        )


def render_followup_text(followups: list[str]) -> None:
    cleaned: list[str] = []
    seen = set()

    for fu in followups or []:
        item = clean_followup_text(fu)
        key = re.sub(r"\s+", " ", item.lower()).strip()
        if item and key not in seen:
            seen.add(key)
            cleaned.append(item)

    if not cleaned:
        return

    st.markdown(
        "\n".join([f"{idx}. {item}" for idx, item in enumerate(cleaned, start=1)])
    )


# =========================
# Session State
# =========================
if "api_base" not in st.session_state:
    st.session_state.api_base = DEFAULT_API_BASE

if "page" not in st.session_state:
    st.session_state.page = "New Chat"

# Stage 2 of the First Conversation Experience: session-only display until
# browser persistence is added and tested in the next stage.
if "fce_static_open" not in st.session_state:
    st.session_state.fce_static_open = True

if "fce_pending_action" not in st.session_state:
    st.session_state.fce_pending_action = None

if "fce_force_open" not in st.session_state:
    st.session_state.fce_force_open = False

if "fce_quote" not in st.session_state:
    st.session_state.fce_quote = secrets.choice(FCE_QUOTES)

def _capture_fce_action() -> None:
    """Persist a CCv2 trigger before any Streamlit refresh can replace it."""
    component_state = st.session_state.get("ini_fce")
    action = getattr(component_state, "action", None)
    if action:
        st.session_state.fce_pending_action = action

splash_icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
splash_icon_data = "data:image/png;base64," + base64.b64encode(
    splash_icon_path.read_bytes()
).decode("ascii")
render_app_splash(
    icon_data=splash_icon_data,
)

if "chat" not in st.session_state:
    st.session_state.chat = {"topic": "", "interrogate": None, "illustrate": None}

if "learning_sessions" not in st.session_state:
    st.session_state.learning_sessions: Dict[str, Dict[str, Any]] = {}

if "learning_active_id" not in st.session_state:
    st.session_state.learning_active_id = None

if "_continue_msg_id" not in st.session_state:
    st.session_state._continue_msg_id = None

if "_last_page_param" not in st.session_state:
    st.session_state._last_page_param = None

if "_nc_continue_q" not in st.session_state:
    st.session_state._nc_continue_q = None

if "_nc_continue_loading_q" not in st.session_state:
    st.session_state._nc_continue_loading_q = None

if "_mnl_continue_loading_id" not in st.session_state:
    st.session_state._mnl_continue_loading_id = None

if "chat_direct_answer" not in st.session_state:
    st.session_state.chat_direct_answer = None

if "chat_sessions" not in st.session_state:
    st.session_state.chat_sessions: Dict[str, Dict[str, Any]] = {}

if "chat_active_id" not in st.session_state:
    st.session_state.chat_active_id = None

if "chat_loaded_sid" not in st.session_state:
    st.session_state.chat_loaded_sid = None

if "chat_branch_history" not in st.session_state:
    st.session_state.chat_branch_history = []

if "chat_popup_sid" not in st.session_state:
    st.session_state.chat_popup_sid = None

if "chat_top_topic_input" not in st.session_state:
    st.session_state.chat_top_topic_input = ""

if "chat_bottom_topic_input" not in st.session_state:
    st.session_state.chat_bottom_topic_input = ""

if "chat_pending_context_clarification" not in st.session_state:
    st.session_state.chat_pending_context_clarification = None
if "chat_pending_qm_confirmation" not in st.session_state:
    st.session_state.chat_pending_qm_confirmation = None
if "chat_pending_discussion_action" not in st.session_state:
    st.session_state.chat_pending_discussion_action = None
if "chat_active_discussion" not in st.session_state:
    st.session_state.chat_active_discussion = None
if "chat_study_mode_established" not in st.session_state:
    st.session_state.chat_study_mode_established = False

if "chat_active_carm_context" not in st.session_state:
    st.session_state.chat_active_carm_context = None
if "chat_user_profile" not in st.session_state:
    st.session_state.chat_user_profile = {}

if "chat_root_topic" not in st.session_state:
    st.session_state.chat_root_topic = ""

if "chat_root_interrogate" not in st.session_state:
    st.session_state.chat_root_interrogate = None

if "chat_root_illustrate" not in st.session_state:
    st.session_state.chat_root_illustrate = None

if "chat_root_intro" not in st.session_state:
    st.session_state.chat_root_intro = ""

if "chat_root_direct_answer" not in st.session_state:
    st.session_state.chat_root_direct_answer = None

if "chat_root_answers" not in st.session_state:
    st.session_state.chat_root_answers = {}

if "chat_root_followups" not in st.session_state:
    st.session_state.chat_root_followups = {}

if "chat_root_open_questions" not in st.session_state:
    st.session_state.chat_root_open_questions = set()

if "chat_root_visited_questions" not in st.session_state:
    st.session_state.chat_root_visited_questions = set()

if "chat_top_enter_submit" not in st.session_state:
    st.session_state.chat_top_enter_submit = False

if "chat_bottom_enter_submit" not in st.session_state:
    st.session_state.chat_bottom_enter_submit = False

if "chat_branch_answers" not in st.session_state:
    st.session_state.chat_branch_answers = []

if "chat_query_log" not in st.session_state:
    st.session_state.chat_query_log = []

# UIB state
if "uib_text" not in st.session_state:
    st.session_state.uib_text = ""
if "uib_mode" not in st.session_state:
    st.session_state.uib_mode = "deep"  # deep|high|quiz

if "_uib_send_requested" not in st.session_state:
    st.session_state._uib_send_requested = False

if "_mnl_send_payload" not in st.session_state:
    st.session_state._mnl_send_payload = None

if "_mnl_composer_revision" not in st.session_state:
    st.session_state._mnl_composer_revision = 0

if "_mnl_pending_request" not in st.session_state:
    st.session_state._mnl_pending_request = None

if "_mnl_generating" not in st.session_state:
    st.session_state._mnl_generating = False

if "_nc_pending_request" not in st.session_state:
    st.session_state._nc_pending_request = None

if "_nc_generating" not in st.session_state:
    st.session_state._nc_generating = False
if "_nc_generating_started_at" not in st.session_state:
    st.session_state._nc_generating_started_at = 0.0

if "_nc_bottom_composer_revision" not in st.session_state:
    st.session_state._nc_bottom_composer_revision = 0

if "_nc_scroll_to_latest_response" not in st.session_state:
    st.session_state._nc_scroll_to_latest_response = False

if "nc_started" not in st.session_state:
    st.session_state.nc_started = False

if "rename_session_sid" not in st.session_state:
    st.session_state.rename_session_sid = None

if "rename_session_page" not in st.session_state:
    st.session_state.rename_session_page = None


def ensure_learning_session() -> str:
    if (
        st.session_state.learning_active_id
        and st.session_state.learning_active_id in st.session_state.learning_sessions
    ):
        return st.session_state.learning_active_id

    sid = f"learn-{secrets.token_urlsafe(12)}"
    st.session_state.learning_sessions[sid] = {
        "created": _user_now().strftime("%b %d.%Y"),
        "messages": [],
        "last_prompt": "",
        "title": "Learning Session",
        "_title_set": False,
    }
    st.session_state.learning_active_id = sid
    return sid


def start_new_learning_session() -> str:
    sid = f"learn-{secrets.token_urlsafe(12)}"
    st.session_state.learning_sessions[sid] = {
        "created": _user_now().strftime("%b %d.%Y"),
        "messages": [],
        "last_prompt": "",
        "title": "Learning Session",
        "_title_set": False,
    }
    st.session_state.learning_active_id = sid
    return sid


def _persist_learning_session(sid: str, sess: Dict[str, Any]) -> None:
    created = sess.get("created") or _user_now().strftime("%b %d.%Y")

    default_titles = {"", "Learning Session", "Session", "New Session"}

    first_user_prompt = ""
    for m in sess.get("messages", []):
        if m.get("role") == "user":
            t = (m.get("text") or "").strip()
            if t:
                first_user_prompt = t
                break

    current_title = (sess.get("title") or "").strip()

    if not sess.get("_title_set", False):
        if (current_title in default_titles) and first_user_prompt:
            sess["title"] = first_user_prompt
            sess["_title_set"] = True
        elif current_title and (current_title not in default_titles):
            sess["_title_set"] = True

    title_to_save = (sess.get("title") or "Learning Session").strip()

    save_session(
        visitor_id=st.session_state.visitor_id,
        session_id=sid,
        title=title_to_save,
        created_at=created,
        messages=sess.get("messages", []),
    )


def _empty_new_chat_state() -> Dict[str, Any]:
    return {
        "topic": "",
        "interrogate": None,
        "illustrate": None,
        "chat_intro": "",
        "chat_answers": {},
        "chat_followups": {},
        "chat_open_questions": [],
        "chat_visited_questions": [],
        "chat_direct_answer": None,
        "chat_seed_done": "",
        "chat_branch_history": [],
        "chat_branch_answers": [],
        "chat_query_log": [],
        "chat_active_discussion": None,
        "chat_active_carm_context": None,
        "chat_study_mode_established": False,
        "chat_user_profile": {},
    }


def _reset_new_chat_state() -> None:
    st.session_state.qc_active_id = None
    st.session_state.qc_state = None
    st.session_state.qc_clarification = None
    st.session_state.qc_pending_request = None
    st.session_state.qc_curricula_ids = []
    st.session_state.chat = {"topic": "", "interrogate": None, "illustrate": None}
    st.session_state.chat_intro = ""
    st.session_state.chat_answers = {}
    st.session_state.chat_followups = {}
    st.session_state.chat_open_questions = set()
    st.session_state.chat_visited_questions = set()
    st.session_state.chat_direct_answer = None
    st.session_state.chat_seed_done = ""
    st.session_state.chat_branch_history = []
    st.session_state.chat_branch_answers = []
    st.session_state.chat_query_log = []
    st.session_state.chat_pending_discussion_action = None
    st.session_state.chat_active_discussion = None
    st.session_state.chat_active_carm_context = None
    st.session_state.chat_study_mode_established = False
    st.session_state.chat_user_profile = {}
    st.session_state.chat_top_topic_input = ""
    st.session_state.chat_bottom_topic_input = ""

    st.session_state.chat_root_topic = ""
    st.session_state.chat_root_interrogate = None
    st.session_state.chat_root_illustrate = None
    st.session_state.chat_root_intro = ""
    st.session_state.chat_root_direct_answer = None
    st.session_state.chat_root_answers = {}
    st.session_state.chat_root_followups = {}
    st.session_state.chat_root_open_questions = set()
    st.session_state.chat_root_visited_questions = set()
    st.session_state._nc_pending_request = None
    st.session_state._nc_generating = False
    st.session_state._nc_generating_started_at = 0.0
    st.session_state._nc_bottom_composer_revision += 1
    st.session_state._nc_scroll_to_latest_response = False
    st.session_state.chat_top_enter_submit = False
    st.session_state.chat_bottom_enter_submit = False
    st.session_state.nc_started = False

def _current_new_chat_payload() -> Dict[str, Any]:
    return {
        "qc_curricula_ids": list(st.session_state.get("qc_curricula_ids") or []),
        "qc_active_id": st.session_state.get("qc_active_id"),
        "topic": (st.session_state.chat.get("topic") or "").strip(),
        "interrogate": st.session_state.chat.get("interrogate"),
        "illustrate": st.session_state.chat.get("illustrate"),
        "chat_intro": st.session_state.chat_intro,
        "chat_answers": st.session_state.chat_answers,
        "chat_followups": st.session_state.chat_followups,
        "chat_open_questions": sorted(list(st.session_state.chat_open_questions)),
        "chat_visited_questions": sorted(list(st.session_state.chat_visited_questions)),
        "chat_direct_answer": st.session_state.chat_direct_answer,
        "chat_seed_done": st.session_state.chat_seed_done,
        "chat_branch_history": st.session_state.chat_branch_history,
        "chat_branch_answers": st.session_state.chat_branch_answers,
        "chat_query_log": st.session_state.chat_query_log,
        "chat_active_discussion": st.session_state.chat_active_discussion,
        "chat_active_carm_context": st.session_state.chat_active_carm_context,
        "chat_study_mode_established": st.session_state.chat_study_mode_established,
        "chat_user_profile": st.session_state.chat_user_profile,

        "chat_root_topic": st.session_state.chat_root_topic,
        "chat_root_interrogate": st.session_state.chat_root_interrogate,
        "chat_root_illustrate": st.session_state.chat_root_illustrate,
        "chat_root_intro": st.session_state.chat_root_intro,
        "chat_root_direct_answer": st.session_state.chat_root_direct_answer,
        "chat_root_answers": st.session_state.chat_root_answers,
        "chat_root_followups": st.session_state.chat_root_followups,
        "chat_root_open_questions": sorted(list(st.session_state.chat_root_open_questions)),
        "chat_root_visited_questions": sorted(list(st.session_state.chat_root_visited_questions)),
    }


def _new_chat_title_from_payload(payload: Dict[str, Any]) -> str:
    if payload.get("qc_curricula_ids"):
        return (payload.get("topic") or "Subject learning").strip()
    root_topic = (payload.get("chat_root_topic") or "").strip()
    if root_topic:
        return root_topic

    topic = (payload.get("topic") or "").strip()
    if topic:
        return topic

    direct = payload.get("chat_direct_answer") or {}
    prompt = (direct.get("prompt") or "").strip() if isinstance(direct, dict) else ""
    if prompt:
        return prompt

    visited = payload.get("chat_visited_questions") or []
    if visited:
        return str(visited[0]).strip()

    query_log = payload.get("chat_query_log") or []
    if query_log and isinstance(query_log[0], dict):
        logged_text = (query_log[0].get("text") or "").strip()
        if logged_text:
            return logged_text

    return "New Chat Session"


def _persist_new_chat_session(sid: Optional[str] = None) -> str:
    payload = _current_new_chat_payload()

    has_meaningful_content = any([
        payload.get("qc_curricula_ids"),
        payload.get("topic"),
        payload.get("interrogate"),
        payload.get("illustrate"),
        payload.get("chat_intro"),
        payload.get("chat_answers"),
        payload.get("chat_direct_answer"),
        payload.get("chat_query_log"),
    ])

    if not has_meaningful_content:
        return st.session_state.chat_active_id or st.session_state.chat_loaded_sid or ""

    if not sid:
        sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid

    if not sid:
        sid = f"chat-{secrets.token_urlsafe(12)}"

    st.session_state.chat_active_id = sid
    st.session_state.chat_loaded_sid = sid

    created = _user_now().strftime("%b %d.%Y")
    existing = st.session_state.chat_sessions.get(sid, {})
    if existing.get("created"):
        created = existing["created"]

    title = _new_chat_title_from_payload(payload)

    st.session_state.chat_sessions[sid] = {
        "created": created,
        "title": title,
        "payload": payload,
    }

    def write_chat() -> None:
        save_session(
            visitor_id=st.session_state.visitor_id,
            session_id=sid,
            title=title,
            created_at=created,
            messages=payload,
        )

    if local_tools:
        local_tools.save_chat(st.session_state, sid, write_chat)
    else:
        write_chat()
    return sid


def _attach_curriculum_to_new_chat(curriculum_id: str, subject: str, prompt: str) -> None:
    """Keep QC in the same persisted New Chat history as other responses."""
    ids = list(st.session_state.get("qc_curricula_ids") or [])
    if curriculum_id not in ids:
        ids.append(curriculum_id)
    st.session_state.qc_curricula_ids = ids
    st.session_state.qc_active_id = curriculum_id
    has_existing_chat = any([
        st.session_state.get("chat_root_topic"),
        st.session_state.get("chat_root_interrogate"),
        st.session_state.get("chat_root_illustrate"),
        st.session_state.get("chat_root_intro"),
        st.session_state.get("chat_root_direct_answer"),
        st.session_state.get("chat_root_answers"),
    ])
    if not has_existing_chat:
        st.session_state.chat["topic"] = subject
    st.session_state.nc_started = True
    _record_chat_query(prompt, "interrogate")
    curriculum_turns = st.session_state.chat_branch_answers
    if not any(
        isinstance(item, dict)
        and item.get("kind") == "curriculum"
        and item.get("curriculum_id") == curriculum_id
        for item in curriculum_turns
    ):
        curriculum_turns.append({
            "kind": "curriculum",
            "topic": prompt.strip() or f"Teach me {subject} as a subject",
            "subject": subject,
            "curriculum_id": curriculum_id,
            "ts": now_label(),
        })
    st.session_state._nc_scroll_to_latest_response = True
    sid = _persist_new_chat_session()
    if sid:
        st.query_params["chat_sid"] = sid


def _record_chat_query(text: str, action: str) -> None:
    """Persist every user submission verbatim, including repeated casual turns."""
    exact_text = text or ""
    if not exact_text.strip():
        return

    st.session_state.chat_query_log.append(
        {
            "id": f"query-{secrets.token_urlsafe(8)}",
            "text": exact_text,
            "action": (action or "interrogate").strip().lower(),
            "ts": now_label(),
        }
    )


def _load_new_chat_session(sid: str) -> bool:
    loaded = load_session(st.session_state.visitor_id, sid)
    if not loaded:
        return False

    payload = loaded.get("messages") or {}
    if not isinstance(payload, dict):
        return False

    st.session_state.qc_curricula_ids = list(payload.get("qc_curricula_ids") or [])
    st.session_state.qc_active_id = payload.get("qc_active_id")
    st.session_state.qc_state = None

    st.session_state.chat_active_id = sid
    st.session_state.chat_loaded_sid = sid
    st.session_state.chat_sessions[sid] = {
        "created": loaded.get("created") or _user_now().strftime("%b %d.%Y"),
        "title": (loaded.get("title") or "New Chat Session"),
        "payload": payload,
    }

    st.session_state.chat = {
        "topic": payload.get("topic") or "",
        "interrogate": payload.get("interrogate"),
        "illustrate": payload.get("illustrate"),
    }
    st.session_state.chat_intro = payload.get("chat_intro") or ""
    st.session_state.chat_answers = payload.get("chat_answers") or {}
    st.session_state.chat_followups = payload.get("chat_followups") or {}
    st.session_state.chat_open_questions = set(payload.get("chat_open_questions") or [])
    st.session_state.chat_visited_questions = set(payload.get("chat_visited_questions") or [])
    st.session_state.chat_direct_answer = payload.get("chat_direct_answer")
    st.session_state.chat_seed_done = payload.get("chat_seed_done") or ""
    st.session_state.chat_branch_history = payload.get("chat_branch_history") or []
    st.session_state.chat_branch_answers = payload.get("chat_branch_answers") or []
    st.session_state.chat_query_log = payload.get("chat_query_log") or []
    st.session_state.chat_active_discussion = payload.get("chat_active_discussion")
    st.session_state.chat_active_carm_context = payload.get("chat_active_carm_context")
    st.session_state.chat_study_mode_established = bool(
        payload.get("chat_study_mode_established", False)
    )
    st.session_state.chat_user_profile = payload.get("chat_user_profile") or {}
    st.session_state.chat_pending_discussion_action = None
    st.session_state.chat_top_topic_input = payload.get("topic") or ""
    st.session_state.chat_bottom_topic_input = ""
    st.session_state.chat_root_topic = payload.get("chat_root_topic") or payload.get("topic") or ""
    st.session_state.chat_root_interrogate = payload.get("chat_root_interrogate")
    st.session_state.chat_root_illustrate = payload.get("chat_root_illustrate")
    st.session_state.chat_root_intro = payload.get("chat_root_intro") or ""
    st.session_state.chat_root_direct_answer = payload.get("chat_root_direct_answer")
    st.session_state.chat_root_answers = payload.get("chat_root_answers") or {}
    st.session_state.chat_root_followups = payload.get("chat_root_followups") or {}
    st.session_state.chat_root_open_questions = set(payload.get("chat_root_open_questions") or [])
    st.session_state.chat_root_visited_questions = set(payload.get("chat_root_visited_questions") or [])

    st.session_state.nc_started = True
    return True


def _activate_root_view_from_loaded_session() -> None:
    st.session_state.chat["interrogate"] = st.session_state.chat_root_interrogate
    st.session_state.chat["illustrate"] = st.session_state.chat_root_illustrate
    st.session_state.chat_intro = st.session_state.chat_root_intro or ""
    st.session_state.chat_answers = dict(st.session_state.chat_root_answers or {})
    st.session_state.chat_followups = dict(st.session_state.chat_root_followups or {})
    st.session_state.chat_open_questions = set(st.session_state.chat_root_open_questions or [])
    st.session_state.chat_visited_questions = set(st.session_state.chat_root_visited_questions or [])
    st.session_state.chat_direct_answer = st.session_state.chat_root_direct_answer
    st.session_state.chat_seed_done = ""

def _sync_chat_root_snapshot() -> None:
    existing_root_interrogate = (
        st.session_state.chat_root_interrogate
        if isinstance(st.session_state.chat_root_interrogate, dict)
        else {}
    )
    existing_root_illustrate = (
        st.session_state.chat_root_illustrate
        if isinstance(st.session_state.chat_root_illustrate, dict)
        else {}
    )

    current_interrogate = st.session_state.chat.get("interrogate")
    current_illustrate = st.session_state.chat.get("illustrate")

    if isinstance(current_interrogate, dict):
        st.session_state.chat_root_interrogate = {
            **current_interrogate,
            "ts": existing_root_interrogate.get("ts") or now_label(),
        }
    else:
        st.session_state.chat_root_interrogate = current_interrogate

    if isinstance(current_illustrate, dict):
        st.session_state.chat_root_illustrate = {
            **current_illustrate,
            "ts": existing_root_illustrate.get("ts") or now_label(),
        }
    else:
        st.session_state.chat_root_illustrate = current_illustrate

    st.session_state.chat_root_intro = st.session_state.chat_intro or ""
    st.session_state.chat_root_direct_answer = st.session_state.chat_direct_answer
    st.session_state.chat_root_answers = dict(st.session_state.chat_answers or {})
    st.session_state.chat_root_followups = dict(st.session_state.chat_followups or {})
    st.session_state.chat_root_open_questions = set(st.session_state.chat_open_questions or [])
    st.session_state.chat_root_visited_questions = set(st.session_state.chat_visited_questions or [])



def _append_chat_branch(prompt: str, kind: str) -> None:
    p = (prompt or "").strip()
    k = (kind or "").strip().lower()

    # Only explicit CTA/FUQ-derived prompts should be stored in popup history.
    # Ordinary typed follow-up topics should not appear there.
    if not p or k not in {"fuq", "cta"}:
        return

    existing = st.session_state.chat_branch_history or []
    key = (p.lower(), k)
    seen = {
        (str(x.get("prompt", "")).strip().lower(), str(x.get("kind", "")).strip().lower())
        for x in existing
        if isinstance(x, dict)
    }

    if key not in seen:
        existing.append({"prompt": p, "kind": k})
        st.session_state.chat_branch_history = existing


def _collect_chat_popup_data(payload: Dict[str, Any]) -> Dict[str, Any]:
    root_topic = (
        (payload.get("chat_root_topic") or "").strip()
        or (payload.get("topic") or "").strip()
        or "Root Topic"
    )

    history = payload.get("chat_branch_history") or []

    fuqs: list[str] = []
    ctas: list[str] = []

    for item in history:
        if not isinstance(item, dict):
            continue
        prompt = (item.get("prompt") or "").strip()
        kind = (item.get("kind") or "").strip().lower()
        if not prompt:
            continue
        if kind == "cta":
            ctas.append(prompt)
        elif kind == "fuq":
            fuqs.append(prompt)

    def _dedupe(seq: list[str]) -> list[str]:
        out = []
        seen = set()
        for x in seq:
            k = x.strip().lower()
            if k and k not in seen:
                seen.add(k)
                out.append(x)
        return out

    return {
        "root_topic": root_topic,
        "fuqs": _dedupe(fuqs),
        "ctas": _dedupe(ctas),
    }


@st.dialog("Resume saved conversation")
def _render_chat_session_popup() -> None:
    sid = st.session_state.chat_popup_sid
    if not sid:
        return

    loaded = load_session(st.session_state.visitor_id, sid)
    if not loaded:
        st.warning("Session could not be loaded.")
        return

    payload = loaded.get("messages") or {}
    if not isinstance(payload, dict):
        st.warning("Session payload is invalid.")
        return

    if payload.get("qc_curricula_ids"):
        subject = escape((loaded.get("title") or payload.get("topic") or "Subject learning").strip())
        st.markdown(
            f'<a class="ini_plain_link ini_popup_resume" href="{_chat_root_href(sid)}" '
            f'target="_self">Resume subject learning: {subject}</a>',
            unsafe_allow_html=True,
        )
        st.caption("Your subject map, chapter questions, and answers are saved in this chat.")
        return

    data = _collect_chat_popup_data(payload)
    root_topic = data["root_topic"]
    fuqs = data["fuqs"]
    ctas = data["ctas"]

    has_visible_bg = any([
        (st.session_state.get("chat") or {}).get("interrogate"),
        (st.session_state.get("chat") or {}).get("illustrate"),
        st.session_state.get("chat_direct_answer"),
        bool(st.session_state.get("chat_answers", {})),
    ])

    fuq_target = "_blank" if has_visible_bg else "_self"

    st.markdown(
        f'<a class="ini_plain_link ini_popup_resume" href="{_chat_root_view_href(sid)}" '
        f'target="_self">Resume conversation: {escape(root_topic)}</a>',
        unsafe_allow_html=True,
    )

    st.markdown("---")

    st.markdown("#### Follow-up questions")
    if fuqs:
        html = ['<div class="ini_popup_section">']
        for item in fuqs:
            href = _chat_branch_href(sid, item)
            html.append(f'<a class="ini_plain_link" href="{href}" target="{fuq_target}">{item}</a>')
        html.append("</div>")
        st.markdown("\n".join(html), unsafe_allow_html=True)
    else:
        st.caption("No follow-up questions have been saved yet.")

    st.markdown("#### Suggested actions")
    if ctas:
        html = ['<div class="ini_popup_section">']
        for item in ctas:
            href = _chat_branch_href(sid, item)
            html.append(f'<a class="ini_plain_link" href="{href}" target="_blank">{item}</a>')
        html.append("</div>")
        st.markdown("\n".join(html), unsafe_allow_html=True)
    else:
        st.caption("No suggested actions have been saved yet.")

# =========================
# API calls
# =========================
def post_json(path: str, payload: Dict[str, Any], timeout: int = 120) -> Dict[str, Any]:
    url = f"{st.session_state.api_base}{path}"
    r = requests.post(url, json=payload, timeout=timeout)
    r.raise_for_status()
    return r.json()


def fetch_study(
    topic: str,
    mode: str = "deep",
    continue_mode: bool = False,
    previous_answer: Optional[str] = None,
    validation_feedback: Optional[list[str]] = None,
    profile_context: Optional[dict[str, str]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"topic": topic, "mode": mode}

    if continue_mode:
        payload["continue_mode"] = True
    if previous_answer:
        payload["previous_answer"] = previous_answer

    if validation_feedback:
        payload["validation_feedback"] = validation_feedback[:8]
    if profile_context:
        payload["profile_context"] = profile_context

    return post_json("/study/ai", payload, timeout=180)


def fetch_interrogate(topic: str) -> Dict[str, Any]:
    return post_json("/interrogate", {"topic": topic}, timeout=240)


def fetch_illustrate(topic: str) -> Dict[str, Any]:
    return post_json("/illustrate", {"topic": topic}, timeout=240)


def fetch_study_full(
    topic: str,
    mode: str = "deep",
    max_rounds: int = 4,
    profile_context: Optional[dict[str, str]] = None,
) -> Dict[str, Any]:
    resp = collect_answer(fetch_study, topic, mode=mode, max_rounds=max_rounds,
                          profile_context=profile_context)
    answer = normalize_whitespace_for_readability(
        normalize_mojibake(resp.get("answer", "") or "")
    )

    validation: Dict[str, Any] = {
        "valid": True,
        "issues": [],
        "repairs": [],
    }
    if mode == "intro":
        validation = validate_structured_learning_answer(answer, topic)
        answer = str(validation.get("answer") or "").strip()
        if resp.get("incomplete") is True or (
            (resp.get("stop_reason") or "").strip().lower() == "max_output_tokens"
        ):
            validation["valid"] = False
            validation["displayable"] = False
            validation.setdefault("fatal_issues", []).append(
                "provider output remained truncated after continuation"
            )
            validation.setdefault("issues", []).append(
                "provider output remained truncated after continuation"
            )
        if not validation.get("valid"):
            retry_resp = fetch_study(
                topic,
                mode="intro",
                validation_feedback=list(validation.get("issues") or []),
                profile_context=profile_context,
            )
            retry_answer = normalize_whitespace_for_readability(
                normalize_mojibake(retry_resp.get("answer", "") or "")
            )
            retry_validation = validate_structured_learning_answer(retry_answer, topic)
            if retry_resp.get("incomplete") is True or (
                (retry_resp.get("stop_reason") or "").strip().lower()
                == "max_output_tokens"
            ):
                retry_validation["valid"] = False
                retry_validation["displayable"] = False
                retry_validation.setdefault("fatal_issues", []).append(
                    "provider retry remained truncated"
                )
                retry_validation.setdefault("issues", []).append(
                    "provider retry remained truncated"
                )
            if retry_validation.get("valid"):
                resp = retry_resp
                answer = str(retry_validation.get("answer") or "").strip()
                retry_validation.setdefault("repairs", []).append(
                    "regenerated invalid structured response"
                )
                validation = retry_validation
            else:
                # Prefer the most complete safe candidate. Quality issues are
                # still reported, but a structurally complete response is not
                # replaced by an opaque failure card.
                candidates = [validation, retry_validation]
                displayable = [item for item in candidates if item.get("displayable")]
                if displayable:
                    validation = min(
                        displayable,
                        key=lambda item: len(item.get("issues") or []),
                    )
                    answer = str(validation.get("answer") or "").strip()
                    validation.setdefault("repairs", []).append(
                        "preserved structurally complete response despite non-fatal quality warnings"
                    )
                else:
                    validation = retry_validation
                    fallback_resp = fetch_study(
                        topic,
                        mode="focused",
                        profile_context=profile_context,
                    )
                    fallback_answer = normalize_whitespace_for_readability(
                        normalize_mojibake(fallback_resp.get("answer", "") or "")
                    ).strip()
                    if (
                        len(fallback_answer.split()) >= 35
                        and fallback_answer.casefold() != "no answer generated."
                    ):
                        resp = fallback_resp
                        answer = fallback_answer
                        validation = {
                            "valid": True,
                            "displayable": True,
                            "fatal_issues": [],
                            "issues": list(retry_validation.get("issues") or []),
                            "repairs": [
                                "replaced incomplete structured draft with a focused topic-specific answer"
                            ],
                        }
        if not validation.get("valid") and not validation.get("displayable"):
            safe_topic = re.sub(r"[<>]", "", re.sub(r"\s+", " ", topic)).strip()
            safe_topic = re.sub(r"[.!?]+$", "", safe_topic).strip()
            answer = (
                f"InI could not validate a complete structured response for {safe_topic}. "
                "The incomplete content was withheld rather than displayed."
            )

    return {
        "answer": answer,
        "incomplete": resp.get("incomplete"),
        "stop_reason": resp.get("stop_reason"),
        "followups": resp.get("followups") or [],
        "validation_failed": not bool(validation.get("valid", True)),
        "validation_issues": validation.get("issues") or [],
        "validation_repairs": validation.get("repairs") or [],
    }


def split_answer_and_embedded_followups(text: str) -> tuple[str, list[str]]:
    if not text:
        return "", []

    text = re.sub(
        r"\s+(Suggested Follow(?:-?up|up)s?(?: Questions)?)\s*:?\s*",
        r"\n\1:\n",
        text,
        flags=re.IGNORECASE,
    )
    lines = text.splitlines()

    marker_patterns = [
        r"^suggested follow-ups?:?$",
        r"^suggested follow-up questions:?$",
    ]

    cta_header_patterns = [
        r"^if you want,?\s+i can\b.*:?\s*$",
        r"^if you'd like,?\s+i can\b.*:?\s*$",
        r"^next i can\b.*:?\s*$",
        r"^would you like\b.*:?\s*$",
        r"^do you want me to\b.*:?\s*$",
        r"^which part should i expand on\b.*:?\s*$",
        r"^should i\b.*:?\s*$",
    ]

    def _clean_fu_line(s: str) -> str:
        s = re.sub(r"^\(?\d+\)?[.)]?\s*", "", s)
        s = re.sub(r"^[-•*o]\s*", "", s)
        return s.strip()

    marker_idx = None
    for i, ln in enumerate(lines):
        s = re.sub(r"[*_`]+", "", (ln or "").strip()).lower()
        if any(re.match(p, s) for p in marker_patterns):
            marker_idx = i
            break

    followups: list[str] = []
    body_lines: list[str] = []

    if marker_idx is not None:
        body_lines = lines[:marker_idx]
        fu_lines = lines[marker_idx + 1:]

        for ln in fu_lines:
            s = _clean_fu_line((ln or "").strip())
            if s:
                followups.append(s)

        return "\n".join(body_lines).strip(), followups

    i = 0
    while i < len(lines):
        raw = lines[i]
        s = (raw or "").strip()
        low = s.lower()

        if any(re.match(p, low) for p in cta_header_patterns):
            body_lines.append("")
            i += 1

            while i < len(lines):
                next_raw = lines[i]
                next_s = (next_raw or "").strip()

                if not next_s:
                    break

                cleaned = _clean_fu_line(next_s)

                if any(re.match(p, cleaned.lower()) for p in cta_header_patterns):
                    i += 1
                    continue

                if cleaned and len(cleaned) >= 8 and not cleaned.endswith(":"):
                    followups.append(cleaned)

                i += 1

            while i < len(lines) and not (lines[i] or "").strip():
                i += 1
            continue

        body_lines.append(raw)
        i += 1

    seen = set()
    deduped = []
    for fu in followups:
        key = fu.strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(fu)

    return "\n".join(body_lines).strip(), deduped


def render_topic_profile(rows: list[tuple[str, str]], compact: bool = False) -> None:
    if compact and rows:
        rows = visible_profile(rows)
    if not rows:
        return

    items = "".join(
        (
            '<div class="ini-topic-profile__item">'
            f'<div class="ini-topic-profile__label">{escape(label)}</div>'
            f'<div class="ini-topic-profile__value">{escape(value)}</div>'
            "</div>"
        )
        for label, value in rows
    )
    profile_classes = "ini-topic-profile"
    if compact:
        profile_classes += " ini-conversation-profile"
    st.markdown(
        (
            f'<div class="{profile_classes}">'
            '<div class="ini-topic-profile__title">'
            '<span class="ini-topic-profile__mark"></span>'
            "<span>Topic Profile</span>"
            "</div>"
            f'<div class="ini-topic-profile__grid">{items}</div>'
            "</div>"
        ),
        unsafe_allow_html=True,
    )


def render_nc_prerequisites(prerequisites: str) -> None:
    text = re.sub(r"\s+", " ", (prerequisites or "")).strip()
    if not text:
        return

    prerequisite_items = split_prerequisite_items(text)
    items_markup = "".join(
        f"<li>{escape(item)}</li>" for item in prerequisite_items
    )

    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-prerequisites-panel">'
            '<div class="ini-topic-profile__title">'
            '<span>Prerequisites</span>'
            '</div>'
            '<div class="ini-nc-prerequisites-panel__content">'
            f'<ul class="ini-nc-prerequisites-list">{items_markup}</ul>'
            '</div>'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


def render_nc_knowledge_map(
    topic: str,
    categories: dict[str, Any],
    *,
    as_html: bool = False,
) -> Optional[str]:
    """Render a compact beginner-first hierarchy from the existing Question Map."""
    question = re.sub(r"\s+", " ", (topic or "")).strip()
    if not question or not isinstance(categories, dict):
        return None

    stage_keys = (
        ("Understand the problem", ("Orientation",)),
        ("Build the foundations", ("Foundations",)),
        ("See how it works", ("Mechanisms",)),
        ("Learn the methods", ("Methods & Tools",)),
        ("Apply and evaluate", ("Applications", "Pitfalls")),
        ("Advance further", ("Advanced / Future",)),
    )
    stages: list[tuple[str, list[Any]]] = []
    for label, keys in stage_keys:
        stage_questions: list[Any] = []
        for key in keys:
            per_key_limit = 2 if len(keys) > 1 else 3
            key_count = 0
            for item in categories.get(key) or []:
                if not isinstance(item, dict):
                    continue
                candidate = re.sub(
                    r"\s+", " ", str(item.get("question") or "")
                ).strip()
                map_entry = expanded_knowledge_map_entry(item, key)
                if candidate and map_entry not in stage_questions:
                    stage_questions.append(map_entry)
                    key_count += 1
                if key_count == per_key_limit:
                    break
        if stage_questions:
            stages.append((label, stage_questions))

    if not stages:
        return None

    compact_projection = compact_knowledge_map_projection(question, categories)
    compact_topic = compact_projection.anchor
    compact_stage_names = {
        "Understand the problem": "Orientation",
        "Build the foundations": "Foundations",
        "See how it works": "Mechanisms",
        "Learn the methods": "Methods",
        "Apply and evaluate": "Applications",
        "Advance further": "Advanced",
    }
    compact_labels = [
        compact_stage_names.get(label, label)
        for label, _ in stages
    ][:6]

    expanded_stages: list[tuple[str, list[Any]]] = stages
    normalized_question = re.sub(r"[^a-z0-9]+", " ", question.lower()).strip()
    if "linear regression" in normalized_question:
        # Linear regression benefits from a subject-specific curriculum in the
        # focused map. Keep the compact preview unchanged while giving the
        # expanded view a complete, continuous learning sequence.
        expanded_stages = [
            (
                "Orientation",
                [
                    ("Definition", "Models the relationship between a continuous response and one or more predictors."),
                    ("Purpose", "Supports prediction, forecasting, explanation, and statistical inference."),
                ],
            ),
            (
                "Classification",
                [
                    ("Simple linear regression", "Uses one predictor to estimate one continuous response."),
                    ("Multiple linear regression", "Uses several predictors while estimating their conditional relationships with the response."),
                    ("Multivariate linear regression", "Models multiple response variables and belongs to a distinct branch."),
                ],
            ),
            (
                "Model foundations",
                [
                    ("Variables and parameters", "Connects predictors, response, intercept, slope, and coefficients."),
                    ("Predictions and residuals", "Separates fitted values from the errors left unexplained by the model."),
                ],
            ),
            (
                "Model fitting",
                [
                    ("Ordinary least squares", "Finds coefficients by minimizing the sum of squared residuals."),
                    ("Coefficient estimation", "Moves from the simple line equation to the general matrix formulation."),
                ],
            ),
            (
                "Interpretation",
                [
                    ("Coefficient meaning", "Explains expected response changes while other predictors remain fixed."),
                    ("Prediction and inference", "Distinguishes forecasting outcomes from explaining estimated relationships."),
                    ("Association and causation", "Prevents regression coefficients from being treated automatically as causal effects."),
                ],
            ),
            (
                "Evaluation",
                [
                    ("Evaluation metrics", "Measures prediction error through absolute, squared, and root-mean-squared error."),
                    ("Goodness of fit", "Examines explained variation using R-squared and adjusted R-squared."),
                    ("Generalization", "Checks whether performance remains reliable on unseen data."),
                ],
            ),
            (
                "Model trust",
                [
                    ("Assumptions", "Covers linearity, independence, constant variance, and distributional conditions."),
                    ("Residual diagnostics", "Uses residual patterns to expose misspecification and unstable errors."),
                    ("Influential data", "Examines multicollinearity, outliers, and high-leverage observations."),
                ],
            ),
            (
                "Improvement and expansion",
                [
                    ("Regularization techniques", "Ridge, lasso, and elastic net control coefficient instability and model complexity."),
                    ("Robust and polynomial regression", "Responds separately to influential outliers and curved relationships."),
                    ("Broader regression families", "Leads to logistic regression and generalized linear models when the response structure changes."),
                ],
            ),
        ]

    branch_parts: list[str] = []
    for index, (label, stage_questions) in enumerate(expanded_stages, start=1):
        leaf_parts: list[str] = []
        for item in stage_questions:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                leaf_content = (
                    '<span class="ini-nc-knowledge-map__leaf-copy">'
                    f'<strong class="ini-nc-knowledge-map__leaf-title">{escape(str(item[0]))}</strong>'
                    f'<span class="ini-nc-knowledge-map__leaf-description">{escape(str(item[1]))}</span>'
                    '</span>'
                )
            else:
                leaf_content = f'<span>{escape(str(item))}</span>'
            leaf_parts.append(
                '<div class="ini-nc-knowledge-map__leaf">'
                '<span class="ini-nc-knowledge-map__leaf-dot"></span>'
                f'{leaf_content}'
                '</div>'
            )
        questions_markup = "".join(leaf_parts)
        side = "left" if index % 2 else "right"
        branch_parts.append(
            f'<section class="ini-nc-knowledge-map__branch-flow ini-nc-knowledge-map__branch-flow--{side}">'
            '<div class="ini-nc-knowledge-map__branch-junction"></div>'
            '<div class="ini-nc-knowledge-map__branch-content">'
            '<div class="ini-nc-knowledge-map__branch-heading">'
            f'<span class="ini-nc-knowledge-map__branch-number">{index:02d}</span>'
            f'<strong>{escape(label)}</strong>'
            '</div>'
            f'<div class="ini-nc-knowledge-map__leaves">{questions_markup}</div>'
            '</div>'
            '</section>'
        )
    branches_markup = "".join(branch_parts)
    compact_stages_markup = "".join(
        (
            '<div class="ini-nc-knowledge-map__compact-stage">'
            f'<span class="ini-nc-knowledge-map__compact-stage-number">{index:02d}</span>'
            f'<span>{escape(label)}</span>'
            '</div>'
        )
        for index, label in enumerate(compact_labels, start=1)
    )
    compact_flow_markup = (
        '<div class="ini-nc-knowledge-map__compact">'
        '<div class="ini-nc-knowledge-map__node">'
        '<strong>Prerequisites</strong><span>Begin with the foundations</span>'
        '</div>'
        '<div class="ini-nc-knowledge-map__connector"></div>'
        '<div class="ini-nc-knowledge-map__node ini-nc-knowledge-map__node--question">'
        f'<strong>{escape(compact_topic)}</strong>'
        '</div>'
        '<div class="ini-nc-knowledge-map__connector"></div>'
        f'<div class="ini-nc-knowledge-map__compact-stages">{compact_stages_markup}</div>'
        '</div>'
    )
    flow_markup = (
        '<div class="ini-nc-knowledge-map__flow">'
        '<div class="ini-nc-knowledge-map__node">'
        '<strong>Prerequisites</strong><span>Build the foundation shown above</span>'
        '</div>'
        '<div class="ini-nc-knowledge-map__connector"></div>'
        '<div class="ini-nc-knowledge-map__node ini-nc-knowledge-map__node--question">'
        f'<strong>{escape(compact_topic)}</strong>'
        '</div>'
        '<div class="ini-nc-knowledge-map__connector"></div>'
        f'<div class="ini-nc-knowledge-map__organic-tree">{branches_markup}</div>'
        '<div class="ini-nc-knowledge-map__connector"></div>'
        '<div class="ini-nc-knowledge-map__node ini-nc-knowledge-map__node--continue">'
        '<strong>Continue into the Question Map</strong>'
        '<span>Explore the detailed questions inside each stage</span>'
        '</div>'
        '</div>'
    )
    map_html = (
        '<div class="ini-topic-profile ini-nc-knowledge-map">'
        '<div class="ini-topic-profile__title"><span>Knowledge Map</span></div>'
        f'{compact_flow_markup}'
        '<details class="ini-nc-knowledge-map__focus">'
        '<summary><span>Focus map</span></summary>'
        '<div class="ini-nc-knowledge-map__focus-panel">'
        '<div class="ini-nc-knowledge-map__focus-surface">'
        '<div class="ini-nc-knowledge-map__focus-title">Knowledge Map</div>'
        f'{flow_markup}'
        '</div></div></details>'
        '</div>'
    )
    if as_html:
        return map_html
    st.markdown(map_html, unsafe_allow_html=True)
    return None


def render_nc_followup_panel(
    followups: list[str],
    sid: Optional[str] = None,
    target: Optional[str] = None,
) -> None:
    cleaned: list[str] = []
    seen = set()

    for followup in followups or []:
        item = clean_followup_text(followup)
        dedupe_key = re.sub(r"\s+", " ", item.lower()).strip()
        if item and dedupe_key not in seen:
            seen.add(dedupe_key)
            cleaned.append(item)

    if not cleaned:
        return

    if target is None:
        target = "_blank"

    cards = "".join(
        (
            f'<a class="ini-nc-followup-panel__item" href="{_chat_branch_href(sid, followup)}" '
            f'target="{target}">'
            f'<span>{index}. {escape(followup)}</span>'
            '<span class="ini-nc-followup-panel__arrow">&rarr;</span>'
            '</a>'
        )
        for index, followup in enumerate(cleaned, start=1)
    )
    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-followup-panel">'
            '<div class="ini-topic-profile__title">'
            '<span>Suggested Follow-ups</span>'
            '</div>'
            f'<div class="ini-topic-profile__grid">{cards}</div>'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


def render_nc_learning_paths(
    learning_paths: list[tuple[str, list[str]]],
) -> None:
    if not learning_paths:
        return

    groups_markup = "".join(
        (
            '<section class="ini-nc-learning-paths__group">'
            f'<div class="ini-nc-learning-paths__heading">{escape(label)}</div>'
            '<ul class="ini-nc-learning-paths__list">'
            + "".join(f"<li>{escape(question)}</li>" for question in questions)
            + "</ul></section>"
        )
        for label, questions in learning_paths
    )
    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-learning-paths">'
            '<div class="ini-topic-profile__title">'
            '<span>Related Learning Paths</span>'
            '</div>'
            f'<div class="ini-nc-learning-paths__grid">{groups_markup}</div>'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


def render_nc_your_question(query: str, profile_rows=(), categories=None) -> None:
    markup = question_context_html(query, profile_rows, categories)
    if markup:
        st.markdown(markup, unsafe_allow_html=True)


def _formula_html(value: Any) -> str:
    """Turn safe, compact equation text into readable mathematical typography."""
    rendered = escape(str(value or "").strip())
    rendered = rendered.replace("-&gt;", "→").replace("&lt;=", "≤").replace("&gt;=", "≥")
    rendered = re.sub(r"\s+\*\s+", " × ", rendered)
    rendered = re.sub(r"_\{([A-Za-z0-9,+−-]+)\}", r"<sub>\1</sub>", rendered)
    rendered = re.sub(r"_([A-Za-z][A-Za-z0-9]*|\d+)", r"<sub>\1</sub>", rendered)
    rendered = re.sub(r"\^\{([^{}<>]+)\}", r"<sup>\1</sup>", rendered)
    rendered = re.sub(r"\^(-?[A-Za-z0-9]+)", r"<sup>\1</sup>", rendered)
    return rendered


def render_nc_core_explanation(explanation: dict[str, Any]) -> None:
    title = str((explanation or {}).get("Title") or "").strip()
    overview = str((explanation or {}).get("Overview") or "").strip()
    update_rule = str((explanation or {}).get("Update rule") or "").strip()
    key_insight = str((explanation or {}).get("Key insight") or "").strip()
    worked_example = str((explanation or {}).get("Worked example") or "").strip()
    variables = (explanation or {}).get("Variables") or []
    steps = (explanation or {}).get("Steps") or []
    if not title or not overview:
        return

    control_id = abs(hash(repr(explanation)))
    open_key = f"nc_core_explanation_open_{control_id}"
    button_key = f"nc_core_explanation_more_{control_id}"
    expanded = bool(st.session_state.get(open_key, False))
    is_long = len(steps) > 3 or bool(worked_example)
    visible_steps = steps if expanded or not is_long else steps[:3]

    variable_markup = "".join(
        '<div class="ini-nc-core-explanation__variable">'
        f'<strong>{_formula_html(symbol)}</strong> — {escape(str(meaning))}'
        '</div>'
        for symbol, meaning in variables
    )
    formula_markup = (
        '<div class="ini-nc-core-explanation__rule">'
        '<span class="ini-nc-core-explanation__rule-label">Core relationship</span>'
        f'{_formula_html(update_rule)}'
        '</div>'
        if update_rule
        else ""
    )
    variables_markup = (
        '<div class="ini-nc-core-explanation__variables-label">Where</div>'
        f'<div class="ini-nc-core-explanation__variables">{variable_markup}</div>'
        if variable_markup
        else ""
    )
    steps_markup = "".join(
        '<div class="ini-nc-core-explanation__step">'
        f'<strong>{escape(str(step.get("Heading") or ""))}</strong><br>'
        f'{emphasis_html(str(step.get("Explanation") or ""))}'
        '</div>'
        for step in visible_steps
        if isinstance(step, dict)
    )
    example_markup = (
        '<div class="ini-nc-core-explanation__example">'
        f'<strong>Worked example</strong><br>{emphasis_html(worked_example)}</div>'
        if worked_example and (expanded or not is_long)
        else ""
    )
    insight_markup = (
        '<div class="ini-nc-core-explanation__insight">'
        f'<strong>Key insight:</strong> {emphasis_html(key_insight)}</div>'
        if key_insight
        else ""
    )

    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-core-explanation">'
            f'<div class="ini-topic-profile__title"><span>{escape(title)}</span></div>'
            f'<div class="ini-nc-core-explanation__overview">{emphasis_html(overview)}</div>'
            + formula_markup
            + variables_markup
            + f'<div class="ini-nc-core-explanation__steps">{steps_markup}</div>'
            + insight_markup
            + example_markup
            + '</div>'
        ),
        unsafe_allow_html=True,
    )
    if is_long and st.button(
        "Show less" if expanded else "More",
        key=button_key,
        type="tertiary",
    ):
        st.session_state[open_key] = not expanded
        st.rerun()


def render_nc_learning_loop(learning_loop: dict[str, Any]) -> None:
    stages = (learning_loop or {}).get("Stages") or []
    outcome = str((learning_loop or {}).get("Outcome") or "").strip()
    if not stages:
        return

    stages_markup = "".join(
        (
            '<div class="ini-nc-learning-loop__stage">'
            f'<span class="ini-nc-learning-loop__number">{index}</span>'
            '<div>'
            f'<div class="ini-nc-learning-loop__heading">{escape(re.sub(r"^\s*\d+\s*[.)-]\s*", "", str(stage.get("Heading") or "")))}</div>'
            f'<div class="ini-nc-learning-loop__copy">{escape(str(stage.get("Explanation") or ""))}</div>'
            '</div></div>'
        )
        for index, stage in enumerate(stages, start=1)
        if isinstance(stage, dict)
    )
    outcome_markup = (
        '<div class="ini-nc-learning-loop__outcome">'
        f'<strong>What the loop achieves:</strong> {escape(outcome)}</div>'
        if outcome
        else ""
    )
    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-learning-loop">'
            '<div class="ini-topic-profile__title"><span>The Complete Learning Loop</span></div>'
            f'<div class="ini-nc-learning-loop__track">{stages_markup}</div>'
            f'{outcome_markup}'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


def render_nc_continue_journey(journey: dict[str, Any]) -> None:
    directions = (journey or {}).get("Directions") or []
    destination = str((journey or {}).get("Destination") or "").strip()
    if not directions:
        return

    directions_markup = "".join(
        (
            '<div class="ini-nc-continue-journey__direction">'
            f'<span class="ini-nc-continue-journey__number">0{index}</span>'
            f'<div class="ini-nc-continue-journey__heading">{escape(str(direction.get("Heading") or ""))}</div>'
            f'<div class="ini-nc-continue-journey__copy">{escape(str(direction.get("Explanation") or ""))}</div>'
            '</div>'
        )
        for index, direction in enumerate(directions, start=1)
        if isinstance(direction, dict)
    )
    destination_markup = (
        '<div class="ini-nc-continue-journey__destination">'
        f'<strong>Your next milestone:</strong> {escape(destination)}</div>'
        if destination
        else ""
    )
    st.markdown(
        (
            '<div class="ini-topic-profile ini-nc-continue-journey">'
            '<div class="ini-topic-profile__title"><span>Continue Your Journey</span></div>'
            f'<div class="ini-nc-continue-journey__path">{directions_markup}</div>'
            f'{destination_markup}'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


def render_nc_section_title(
    title: str,
    subtitle: str = "",
    card_class: str = "",
) -> None:
    class_name = "ini-nc-section-title"
    if card_class:
        class_name = f"{class_name} {card_class}"
    st.markdown(
        (
            f'<div class="{class_name}">'
            '<span class="ini-nc-section-title__mark"></span>'
            f"<span>{escape(title)}</span>"
            "</div>"
        ),
        unsafe_allow_html=True,
    )
    if subtitle:
        st.markdown(
            f'<div class="ini-nc-section-subtitle">{escape(subtitle)}</div>',
            unsafe_allow_html=True,
        )


def render_nc_intro_preview(
    body: str,
    core_explanation: Optional[dict[str, Any]] = None,
    *,
    as_html: bool = False,
) -> Optional[str]:
    text = normalize_response_accuracy((body or "").strip(), body)
    text = re.sub(
        r"^(?:#{1,6}\s*)?Introduction\s*:?\s*",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    ).strip()
    if not text:
        return None

    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if core_explanation and len(parts) >= 3:
        # The opening definition belongs to Core Explanation. Preserve the
        # genuinely contextual sentences that follow it in the same paragraph.
        opening_sentences = re.split(r"(?<=[.!?])\s+", parts[0])
        contextual_opening = " ".join(opening_sentences[1:]).strip()
        parts = ([contextual_opening] if contextual_opening else []) + parts[1:]
        parts = [
            part
            for part in parts
            if not re.match(
                r"^(?:Why it matters\s*:|How to use\b)",
                part,
                flags=re.IGNORECASE,
            )
        ]
        pruned_parts: list[str] = []
        for part in parts:
            sentences = re.split(r"(?<=[.!?])\s+", part)
            sentences = [
                sentence
                for sentence in sentences
                if not re.search(
                    r"(?:practical work cycles through|governing objective|"
                    r"how to use\b|question map|hands-on practice)",
                    sentence,
                    flags=re.IGNORECASE,
                )
            ]
            cleaned_part = " ".join(sentence.strip() for sentence in sentences if sentence.strip())
            if cleaned_part:
                pruned_parts.append(cleaned_part)
        parts = pruned_parts
        if not parts:
            parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()][1:2]

    def intro_sections_html(items: list[str], start_index: int = 0) -> str:
        def split_major_areas(value: str) -> tuple[list[str], str]:
            structured_areas, structured_lead = split_intro_major_areas(value)
            # Prose containing commas or conjunctions is still prose. Only an
            # explicitly numbered/lettered enumeration is safe to render as a
            # list; heuristic splitting produced grammatical fragments.
            return structured_areas, structured_lead

        html_parts = []
        for item_index, item in enumerate(items, start=start_index):
            heading = ""
            copy = item
            section_patterns = (
                (r"^Purpose\s*:\s*", "Purpose"),
                (
                    r"^(?:Its|The)\s+purpose\s+is\s+(?:practical\s*[—–-]\s*)?",
                    "Purpose",
                ),
                (r"^Major areas\s*:\s*", "Major areas"),
                (
                    r"^Major areas(?:\s+(?:inside|within)\s+.+?)?\s+are\s+",
                    "Major areas",
                ),
                (
                    r"^Who should study this next\s*:\s*",
                    "Who should study this next",
                ),
            )
            for pattern, label in section_patterns:
                if re.match(pattern, copy, flags=re.IGNORECASE):
                    heading = label
                    copy = re.sub(pattern, "", copy, count=1, flags=re.IGNORECASE).strip()
                    if copy:
                        copy = copy[0].upper() + copy[1:]
                    break
            if not heading and item_index == 0:
                heading = "Purpose"

            content_html = f"<p>{emphasis_html(copy).replace(chr(10), '<br>')}</p>"
            if heading == "Major areas":
                areas, remainder = split_major_areas(copy)
                if areas:
                    list_items = "".join(f"<li>{emphasis_html(area)}</li>" for area in areas)
                    lead_html = (
                        f'<p class="ini-nc-intro-copy__lead">{emphasis_html(remainder)}</p>'
                        if remainder
                        else ""
                    )
                    content_html = (
                        f"{lead_html}"
                        f'<ul class="ini-nc-intro-copy__list">{list_items}</ul>'
                    )
            heading_html = (
                f'<div class="ini-nc-intro-copy__heading">{escape(heading)}</div>'
                if heading
                else ""
            )
            html_parts.append(
                '<section class="ini-nc-intro-copy__section">'
                f"{heading_html}{content_html}"
                "</section>"
            )
        return "".join(html_parts)

    preview_markup = intro_sections_html(parts[:1])
    more_markup = ""
    if len(parts) > 1:
        remaining_markup = intro_sections_html(parts[1:], start_index=1)
        more_markup = (
            '<details class="ini-nc-intro-more">'
            '<summary>'
            '<span class="ini-nc-intro-more__more">More</span>'
            '<span class="ini-nc-intro-more__less">Show less</span>'
            '</summary>'
            f'<div class="ini-nc-intro-more__content">{remaining_markup}</div>'
            '</details>'
        )

    intro_html = (
        '<div class="ini-topic-profile ini-nc-intro-panel">'
        '<div class="ini-topic-profile__title">'
        '<span class="ini-topic-profile__mark"></span>'
        '<span>Introduction</span>'
        '</div>'
        '<div class="ini-topic-profile__item ini-nc-intro-copy">'
        f'{preview_markup}{more_markup}'
        '</div>'
        '</div>'
    )
    if as_html:
        return intro_html
    st.markdown(intro_html, unsafe_allow_html=True)
    return None


def render_nc_overview_pair(
    topic: str,
    categories: dict[str, Any],
    intro_body: str,
    core_explanation: Optional[dict[str, Any]] = None,
) -> None:
    """Render the Knowledge Map preview and Introduction as one aligned row."""
    knowledge_map_html = render_nc_knowledge_map(
        topic,
        categories,
        as_html=True,
    )
    introduction_html = render_nc_intro_preview(
        intro_body,
        core_explanation,
        as_html=True,
    )
    cards = "".join(
        card for card in (knowledge_map_html, introduction_html) if card
    )
    if not cards:
        return
    wrapper_class = (
        "ini-nc-overview-grid"
        if knowledge_map_html and introduction_html
        else "ini-nc-overview-grid ini-nc-overview-grid--single"
    )
    st.markdown(
        f'<div class="{wrapper_class}">{cards}</div>',
        unsafe_allow_html=True,
    )


def render_nc_question_map_tabs() -> None:
    labels = [
        "Orientation",
        "Foundations",
        "Mechanisms",
        "Methods & Tools",
        "Applications",
        "Pitfalls",
        "Advanced / Future",
    ]
    tabs = "".join(f'<span class="ini-nc-map-tab">{escape(label)}</span>' for label in labels)
    st.markdown(f'<div class="ini-nc-map-tabs">{tabs}</div>', unsafe_allow_html=True)


def normalize_clicked_followup_prompt(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return s

    lowered = s.lower()

    patterns = [
        r"^would you like\s+",
        r"^do you want\s+",
        r"^want\s+",
        r"^interested in\s+",
    ]

    for p in patterns:
        if re.match(p, lowered):
            s = re.sub(p, "", s, flags=re.IGNORECASE).strip()
            break

    replacements = [
        ("a short checklist", "Give me a short checklist"),
        ("a concise comparison", "Give me a concise comparison"),
        ("a compact example", "Give me a compact example"),
        ("a practical checklist", "Give me a practical checklist"),
        ("a short plan", "Give me a short plan"),
    ]

    low2 = s.lower()
    for old, new in replacements:
        if low2.startswith(old):
            s = new + s[len(old):]
            break

    s = s.rstrip(" ?")
    return s      




# =========================
# URL / Query routing
# =========================
qp = st.query_params
page_param = (qp.get("page") or "home").lower()
learn_sid = (qp.get("learn_sid") or "").strip()
chat_sid = (qp.get("chat_sid") or "").strip()
popup_chat_sid = (qp.get("popup_chat_sid") or "").strip()
chat_root = (qp.get("chat_root") or "").strip()
chat_q = (qp.get("chat_q") or "").strip()
learn_q = (qp.get("learn_q") or "").strip()
session_action = (qp.get("session_action") or "").strip().lower()
session_sid = (qp.get("session_sid") or "").strip()
show_update = (qp.get("show_update") or "").strip() == "1"

param_to_page = {
    "home": "Home",
    "chat": "New Chat",
    "learn": "My New Learning",
    "proj": "New Project",
}

if page_param in param_to_page:
    new_page = param_to_page[page_param]
    st.session_state.page = new_page


previous_page_param = st.session_state.get("_last_page_param")
previous_chat_sid_param = st.session_state.get("_last_chat_sid_param")

if (
    page_param == "chat"
    and not chat_sid
    and not chat_q
    and not popup_chat_sid
    and (previous_page_param != "chat" or bool(previous_chat_sid_param))
):
    _reset_new_chat_state()
    st.session_state.chat_active_id = None
    st.session_state.chat_loaded_sid = None

st.session_state._last_page_param = page_param
st.session_state._last_chat_sid_param = chat_sid

if popup_chat_sid:
    st.session_state.chat_popup_sid = popup_chat_sid
else:
    st.session_state.chat_popup_sid = None

if learn_sid:
    loaded = load_session(st.session_state.visitor_id, learn_sid)
    if loaded:
        st.session_state.learning_active_id = learn_sid
        st.session_state.learning_sessions[learn_sid] = {
            "created": loaded.get("created") or _user_now().strftime("%b %d.%Y"),
            "messages": loaded.get("messages") or [],
            "title": (loaded.get("title") or "Learning Session"),
            "last_prompt": "",
            "_title_set": (loaded.get("title") or "").strip() not in {"", "Learning Session", "Session", "New Session"},
        }

if chat_sid:
    if st.session_state.chat_loaded_sid != chat_sid:
        _load_new_chat_session(chat_sid)
    elif (
        not st.session_state.chat.get("topic")
        or (
            not st.session_state.get("chat_branch_answers")
            and not st.session_state.chat.get("interrogate")
            and not st.session_state.chat.get("illustrate")
            and not st.session_state.get("chat_direct_answer")
            and not st.session_state.get("chat_answers")
            and not st.session_state.get("chat_root_interrogate")
            and not st.session_state.get("chat_root_illustrate")
            and not st.session_state.get("chat_root_direct_answer")
            and not st.session_state.get("chat_root_answers")
        )
    ):
        _load_new_chat_session(chat_sid)

if chat_sid and chat_root == "1":
    if st.session_state.chat_loaded_sid != chat_sid or (
        not st.session_state.chat_root_interrogate
        and not st.session_state.chat_root_illustrate
        and not st.session_state.chat_root_intro
        and not st.session_state.chat_root_answers
    ):
        _load_new_chat_session(chat_sid)
    _activate_root_view_from_loaded_session()

if session_action and session_sid:
    if session_action == "delete":
        delete_session(st.session_state.visitor_id, session_sid)

        if st.session_state.chat_active_id == session_sid:
            st.session_state.chat_active_id = None
            st.session_state.chat_loaded_sid = None

        if st.session_state.learning_active_id == session_sid:
            st.session_state.learning_active_id = None

        _reset_query_to_page(page_param)
        st.rerun()

    elif session_action == "rename":
        st.session_state.rename_session_sid = session_sid
        st.session_state.rename_session_page = page_param
        _reset_query_to_page(page_param)






# =========================
# Sidebar
# =========================
with st.sidebar:
    sidebar_logo_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
    sidebar_logo_data = base64.b64encode(sidebar_logo_path.read_bytes()).decode("ascii")
    st.markdown(
        f'''<div class="ini-sidebar-logo">
              <img src="data:image/png;base64,{sidebar_logo_data}" alt="" style="display:block; width:43px; height:70px; object-fit:contain; margin-right:2px; filter:drop-shadow(0 3px 6px rgba(245,27,63,.12));">
              <div style="display:flex; flex-direction:column; align-items:flex-start; justify-content:center; margin-left:2px;">
                <span style="font-size:35px; font-weight:700; line-height:1; letter-spacing:-1.3px; color:#0f172a;">InI<span style="color:#f51b3f;">.ai</span></span>
                <span style="margin-top:5px; font-size:10px; font-weight:500; line-height:1.15; letter-spacing:.12px; color:#667085;">First Question Engine</span>
              </div>
            </div>''',
        unsafe_allow_html=True,
    )

    def _render_clock_tile():
        cp = clock_parts()
        render_sidebar_clock(
            f'''
            <div class="clock_tile">
              <div class="clock_center">
                <div class="clock_date_group">
                  <svg class="clock_calendar_icon" viewBox="0 0 32 32" fill="none" aria-hidden="true">
                    <rect x="4.5" y="7.5" width="23" height="20" rx="4" stroke="currentColor" stroke-width="1.7"/>
                    <path d="M4.5 12.5h23M10 4.5v6M22 4.5v6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
                    <circle cx="23" cy="23" r="1.6" fill="#f51b3f"/>
                  </svg>
                  <div class="clock_date_stack">
                    <span class="clock_day">{cp["dow"]}</span>
                    <span class="clock_date">{cp["date"]}</span>
                  </div>
                </div>
                <div class="clock_time_group">
                  <svg class="clock_face_icon" viewBox="0 0 32 32" fill="none" aria-hidden="true">
                    <circle cx="16" cy="16" r="11.5" stroke="currentColor" stroke-width="1.7"/>
                    <path d="M16 16V11" transform="rotate({cp['hour_angle']} 16 16)" stroke="#f51b3f" stroke-width="1.9" stroke-linecap="round"/>
                    <path d="M16 16V8.5" transform="rotate({cp['minute_angle']} 16 16)" stroke="#f51b3f" stroke-width="1.9" stroke-linecap="round"/>
                  </svg>
                  <div class="clock_time">{cp["time"]}</div>
                  <div class="clock_ampm">{cp["ampm"]}</div>
                </div>
              </div>
              <div class="badge">v0.1.8 &nbsp;&middot;&nbsp; Question Intelligence</div>
            </div>
            ''',
            **({"companion_icon": splash_icon_data, "companion_page": page_param}
               if local_tools else {}),
        )

    # Tick in the browser only: never rerun or dim the chat to update the clock.
    _render_clock_tile()
    if local_tools:
        local_tools.observe()

    def _open_new_chat_update() -> None:
        st.session_state._nc_force_update_version = NEW_CHAT_UPDATE_VERSION
        _reset_query_to_page("chat")

    if _new_chat_update_window_active():
        st.button(
            "What's new",
            key="ini_sidebar_whats_new",
            type="tertiary",
            on_click=_open_new_chat_update,
        )

    st.markdown('<div class="ini-sidebar-section">Navigation</div>', unsafe_allow_html=True)
    intro_nav_href = _private_href(page="home")
    chat_nav_href = _private_href(page="chat")
    learn_nav_href = _private_href(page="learn")
    project_nav_href = _private_href(page="proj")
    st.markdown(
        f"""
        <div class="ini-sidebar-nav">
          <a class="ini-sidebar-nav-card {'is-active' if page_param == 'home' else ''}"
             href="{intro_nav_href}" target="_self"><svg class="ini-sidebar-nav-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M3.5 10.7 12 3.8l8.5 6.9" stroke="currentColor" stroke-width="1.7"/><path d="M5.5 9.3v10h13v-10M9.3 19.3v-5.8h5.4v5.8" stroke="currentColor" stroke-width="1.7"/></svg><span>Introduction</span></a>
          <a class="ini-sidebar-nav-card {'is-active' if page_param == 'chat' else ''}"
             href="{chat_nav_href}" target="_self"><svg class="ini-sidebar-nav-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5.2 5.5h13.6a3.2 3.2 0 0 1 3.2 3.2v5.1a3.2 3.2 0 0 1-3.2 3.2h-6.4L7 20.4 8.1 17H5.2A3.2 3.2 0 0 1 2 13.8V8.7a3.2 3.2 0 0 1 3.2-3.2Z" stroke="currentColor" stroke-width="1.7"/></svg><span>New Chat</span></a>
          <a class="ini-sidebar-nav-card {'is-active' if page_param == 'learn' else ''}"
             href="{learn_nav_href}" target="_self"><svg class="ini-sidebar-nav-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m12 5.2-7.8 4L12 13.3l7.8-4.1L12 5.2Z" stroke="currentColor" stroke-width="1.7"/><path d="m5.8 11.6-1.6.9 7.8 4.1 7.8-4.1-1.6-.9M5.8 14.9l-1.6.9 7.8 4.1 7.8-4.1-1.6-.9" stroke="currentColor" stroke-width="1.7"/></svg><span class="ini-sidebar-nav-copy"><span class="ini-sidebar-nav-title">My New Learning</span><small class="ini-sidebar-nav-status">{"PDF" if PDF_TRIAL else "Not available"}</small></span></a>
          <a class="ini-sidebar-nav-card {'is-active' if page_param == 'proj' else ''}"
             href="{project_nav_href}" target="_self"><svg class="ini-sidebar-nav-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M8.3 3.5h3.2v3.1a2 2 0 1 0 4 0V3.5h3v5h-3a2 2 0 1 0 0 4h3v8h-8v-3a2 2 0 1 0-4 0v3h-3v-8h3a2 2 0 1 0 0-4h-3v-5h4.8Z" stroke="currentColor" stroke-width="1.65"/></svg><span class="ini-sidebar-nav-copy"><span class="ini-sidebar-nav-title">New Project</span><small class="ini-sidebar-nav-status">Coming soon</small></span></a>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if DEV_MODE:
        st.markdown("<hr/>", unsafe_allow_html=True)
        with st.expander("API Settings (dev)", expanded=False):
            st.session_state.api_base = st.text_input("API base", st.session_state.api_base)

    st.markdown('<div class="ini-chat-divider"></div>', unsafe_allow_html=True)
    st.markdown('<div class="ini-sidebar-section ini-chat-section-title">Your Chat</div>', unsafe_allow_html=True)

    chat_rows = [
        row
        for row in list_sessions(st.session_state.visitor_id, limit=30)
        if str(row[0]).startswith("chat-")
    ]
    if chat_rows:
        html = []
        for sid, title, created_at, updated_at in chat_rows:
            label = truncate_session_text((title or "New Chat Session").strip(), max_chars=26)
            sidebar_date = _format_sidebar_date(created_at or "")

            html.append(f"""
            <div class="ini_session_row ini_chat_session_row">
              <a class="ini_sidebar_link ini_session_lead" href="{_chat_popup_href(sid)}" target="_self">
                <svg class="ini_session_icon" viewBox="0 0 32 32" fill="none" aria-hidden="true">
                  <path d="M4 5h24v17H14l-6 4v-4H4V5Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="miter"/>
                </svg>
                <span class="ini_session_copy">
                  <span class="ini_session_title">{label}</span>
                  <span class="ini_session_date">{sidebar_date}</span>
                </span>
              </a>
              <div class="ini_session_menu">
                <details>
                  <summary>⋮</summary>
                  <div class="ini_session_dropdown">
                    <a href="{_chat_rename_href(sid)}" target="_self">Rename</a>
                    <a href="{_chat_delete_href(sid)}" target="_self">Delete</a>
                  </div>
                </details>
              </div>
            </div>
            """)

        visible_chat_html = re.sub(r">\s+<", "><", "".join(html[:5])).strip()
        hidden_chat_html = re.sub(r">\s+<", "><", "".join(html[5:])).strip()
        chat_more_html = (
            '<details class="ini-sidebar-more"><summary></summary>'
            f'<div class="ini-sidebar-more__rows">{hidden_chat_html}</div></details>'
            if hidden_chat_html
            else ''
        )
        st.markdown(
            '<div class="ini-sidebar-session-list ini-chat-session-list">'
            + visible_chat_html
            + chat_more_html
            + '</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown('<div class="small" style="color:var(--muted);">No chat sessions yet.</div>', unsafe_allow_html=True)

    st.markdown('<div class="ini-chat-divider"></div>', unsafe_allow_html=True)
    st.markdown('<div class="ini-sidebar-section ini-chat-section-title">Your Learning</div>', unsafe_allow_html=True)
    if PDF_TRIAL:
        pdf_learning.sidebar(st.session_state.visitor_id, _private_href)


    rows = (
        [
            row
            for row in list_sessions(st.session_state.visitor_id, limit=30)
            if str(row[0]).startswith("learn-")
        ]
        if MNL_AVAILABLE
        else []
    )
    if rows:
        html = []
        for sid, title, created_at, updated_at in rows:
            label = truncate_session_text((title or "Learning Session").strip(), max_chars=26)
            mmdd = _format_short_mmdd(created_at or "")

            html.append(f"""
            <div class="ini_session_row">
            <a class="ini_sidebar_link ini_session_lead" href="{_learn_session_href(sid)}" target="_self">
              <svg class="ini_session_icon" viewBox="0 0 32 32" fill="none" aria-hidden="true">
                <path d="M5 7.5c4.4 0 7.6 1 11 3.4v15C12.6 23.5 9.4 22.5 5 22.5v-15Zm22 0c-4.4 0-7.6 1-11 3.4v15c3.4-2.4 6.6-3.4 11-3.4v-15Z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>
              </svg>
              <span class="ini_session_copy">
                <span class="ini_session_title">{label}</span>
                <span class="ini_session_date">{mmdd}</span>
              </span>
            </a>
            <div class="ini_session_menu">
                <details>
                <summary>⋯</summary>
                <div class="ini_session_dropdown">
                    <a href="{_learn_rename_href(sid)}" target="_self">Rename</a>
                    <a href="{_learn_delete_href(sid)}" target="_self">Delete</a>
                </div>
                </details>
            </div>
            </div>
            """)

        visible_learning_html = re.sub(r">\s+<", "><", "".join(html[:5])).strip()
        hidden_learning_html = re.sub(r">\s+<", "><", "".join(html[5:])).strip()
        learning_more_html = (
            '<details class="ini-sidebar-more"><summary></summary>'
            f'<div class="ini-sidebar-more__rows">{hidden_learning_html}</div></details>'
            if hidden_learning_html
            else ''
        )
        st.markdown(
            '<div class="ini-sidebar-session-list">'
            + visible_learning_html
            + learning_more_html
            + '</div>',
            unsafe_allow_html=True,
        )
    elif not PDF_TRIAL:
        st.markdown(
            '''<div class="ini-sidebar-empty">
                 <span class="ini-sidebar-empty-icon">♧</span>
                 <div><div class="ini-sidebar-empty-title">Learning is not available yet</div>
                 <div class="ini-sidebar-empty-copy">This area is not ready for testing.</div></div>
               </div>''',
            unsafe_allow_html=True,
        )

    st.markdown('<div class="ini-chat-divider"></div>', unsafe_allow_html=True)
    st.markdown('<div class="ini-sidebar-section ini-chat-section-title">Your Project</div>', unsafe_allow_html=True)
    st.markdown(
        '''<div class="ini-sidebar-empty">
             <svg class="ini-sidebar-empty-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true" style="width:21px;height:21px;flex:0 0 21px;">
               <path d="M3.5 6.5h6l1.8 2h9.2v9.8a2.2 2.2 0 0 1-2.2 2.2H5.7a2.2 2.2 0 0 1-2.2-2.2V6.5Z" stroke="currentColor" stroke-width="1.65" stroke-linejoin="round"/>
             </svg>
             <div><div class="ini-sidebar-empty-title">Projects are coming soon</div>
             <div class="ini-sidebar-empty-copy">Project creation is not available in this release.</div></div>
           </div>''',
        unsafe_allow_html=True,
    )

    render_user_profile_menu(
        can_sign_out=google_signin_enabled and not local_developer_enabled(),
        on_exit=sign_out,
        on_settings=show_account_settings if google_signin_enabled and not local_developer_enabled() else None,
    )

    if google_signin_enabled and not local_developer_enabled():
        signout_icon_svg = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="-1 -1 26 26" fill="none" stroke="#eb526c" stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round">
          <path d="M17.5 5.3a8.5 8.5 0 1 0 0 13.4"/>
          <path d="M12 12h10m-3.5-3.5L22 12l-3.5 3.5"/>
        </svg>'''
        signout_icon_data = base64.b64encode(signout_icon_svg.encode("utf-8")).decode("ascii")
        st.html(f'''<style>
          [data-testid="stSidebar"] .st-key-account_signout {{
            position:fixed;left:212px;bottom:5px;width:38px;z-index:22;
          }}
          .st-key-account_signout button {{
            width:38px !important;min-width:38px !important;min-height:36px !important;height:36px !important;padding:0 !important;
            gap:0 !important;justify-content:center !important;
            border:0 !important;background:transparent !important;box-shadow:none !important;
          }}
          .st-key-account_signout button p {{font-size:0 !important;line-height:0 !important;}}
          .st-key-account_signout button > div {{position:absolute;width:0;overflow:hidden;}}
          .st-key-account_signout button::before {{
            content:"";width:23px;height:23px;flex:0 0 23px;display:block;
            background:url("data:image/svg+xml;base64,{signout_icon_data}") center/contain no-repeat;
          }}
          .st-key-account_signout button:hover {{background:rgba(229,29,66,.06);}}
          [data-testid="stSidebar"]:is([aria-expanded="false"], [data-collapsed="true"]) .st-key-account_signout {{display:none;}}
          @media(max-width:720px) {{
            [data-testid="stSidebar"] .st-key-account_signout {{left:calc(min(70vw,320px) - 76px);}}
          }}
        </style>''')
        st.button("Sign out", on_click=sign_out, key="account_signout", help="Sign out", width=38)

# On phones, begin with navigation collapsed. The document-level marker keeps
# Streamlit reruns from closing the drawer again after the user opens it.
st.iframe(
    """
    <script>
    (() => {
      try {
        const doc = window.parent.document;
        const win = window.parent;
        const root = doc.documentElement;

        if (!win.matchMedia('(max-width: 720px)').matches) return;
        if (root.dataset.iniMobileSidebarInitialized === 'true') return;
        root.dataset.iniMobileSidebarInitialized = 'true';

        let attempts = 0;
        const collapseMobileSidebar = () => {
          const sidebar = doc.querySelector('[data-testid="stSidebar"]');
          if (sidebar && sidebar.getAttribute('aria-expanded') !== 'true') return;

          const control = doc.querySelector(
            '[data-testid="stSidebarCollapseButton"]'
          );
          if (sidebar && control) {
            const button = control.matches('button')
              ? control
              : control.querySelector('button');
            (button || control).click();
            return;
          }

          attempts += 1;
          if (attempts < 40) win.setTimeout(collapseMobileSidebar, 50);
        };

        collapseMobileSidebar();
      } catch (err) {}
    })();
    </script>
    """,
    height=1,
    tab_index=-1,
)

# Keep each dismissible speech bubble attached to the exact Question Map stage
# it describes, including when the stage capsules wrap on narrow screens.
st.iframe(
    """
    <script>
    (() => {
      try {
        const doc = window.parent.document;
        const win = window.parent;
        const old = win.__iniDirectAnswerPointerSync;
        if (old?.observer) old.observer.disconnect();
        if (old?.resizeObserver) old.resizeObserver.disconnect();
        if (old?.poll) win.clearInterval(old.poll);
        if (old?.onResize) win.removeEventListener('resize', old.onResize);
        if (old?.onScroll) doc.removeEventListener('scroll', old.onScroll, true);

        let frame = 0;
        const sync = () => {
          frame = 0;
          const pointers = doc.querySelectorAll(
            'div[class*="st-key-direct_answer_pointer_stage_"]'
          );
          for (const pointer of pointers) {
            const stageMatch = pointer.className.match(
              /st-key-direct_answer_pointer_stage_(\\d)_/
            );
            if (!stageMatch) continue;
            const stageIndex = Number(stageMatch[1]);
            const panel = pointer.closest(
              '.st-key-root_question_map_panel, '
              + 'div[class*="st-key-branch_question_map_panel_"]'
            );
            const stages = panel?.querySelectorAll(
              '[data-testid="stRadioOption"]'
            );
            const stage = stages?.[stageIndex];
            if (!stage) continue;

            const stageRect = stage.getBoundingClientRect();
            pointer.style.setProperty(
              '--ini-direct-pointer-left',
              `${stageRect.left + stageRect.width / 2}px`
            );
            pointer.style.setProperty(
              '--ini-direct-pointer-top',
              `${stageRect.top}px`
            );
          }
        };
        const schedule = () => {
          if (!frame) frame = win.requestAnimationFrame(sync);
        };
        const poll = win.setInterval(schedule, 180);
        const onResize = schedule;
        const onScroll = schedule;
        win.addEventListener('resize', onResize, { passive: true });
        doc.addEventListener('scroll', onScroll, { passive: true, capture: true });
        win.__iniDirectAnswerPointerSync = {
          poll, onResize, onScroll
        };
        schedule();
      } catch (err) {}
    })();
    </script>
    """,
    height=1,
    tab_index=-1,
)

@st.dialog("Rename Session")
def _render_rename_session_dialog() -> None:
    sid = st.session_state.rename_session_sid
    if not sid:
        return

    loaded = load_session(st.session_state.visitor_id, sid)
    current_title = ""
    if loaded:
        current_title = (loaded.get("title") or "").strip()

    new_title = st.text_input("Session name", value=current_title, key="rename_session_input")

    c1, c2 = st.columns(2)
    with c1:
        if st.button("Save", key="rename_session_save_btn"):
            rename_session(
                st.session_state.visitor_id,
                sid,
                new_title.strip(),
            )
            st.session_state.rename_session_sid = None
            st.session_state.rename_session_page = None
            st.rerun()
    with c2:
        if st.button("Cancel", key="rename_session_cancel_btn"):
            st.session_state.rename_session_sid = None
            st.session_state.rename_session_page = None
            st.rerun()

if st.session_state.chat_popup_sid:
    _render_chat_session_popup()

if st.session_state.rename_session_sid:
    _render_rename_session_dialog()







# =========================
# Pages
# =========================

def page_home():
    st.caption("[Privacy policy](?page=privacy)")
    st.markdown(
        """
        <style>
        @keyframes iniIntroCardArrival {
            0% {
                opacity: 0;
                transform: translateY(32px) scale(0.985);
                filter: blur(3px);
            }
            62% {
                opacity: 1;
                filter: blur(0);
            }
            82% {
                opacity: 1;
                transform: translateY(-2px) scale(1);
                filter: blur(0);
            }
            100% {
                opacity: 1;
                transform: translateY(0) scale(1);
                filter: blur(0);
            }
        }

        .st-key-intro_welcome_card,
        .st-key-intro_new_chat_card,
        .st-key-intro_release_history_card,
        .st-key-intro_release_card,
        .st-key-intro_learning_card {
            animation: iniIntroCardArrival 720ms cubic-bezier(0.16, 1, 0.3, 1) both;
            will-change: opacity, transform, filter;
        }

        .st-key-intro_welcome_card {
            animation-delay: 70ms;
        }

        .st-key-intro_new_chat_card {
            animation-delay: 210ms;
        }

        .st-key-intro_release_history_card,
        .st-key-intro_release_card {
            animation-delay: 350ms;
        }

        .st-key-intro_learning_card {
            animation-delay: 490ms;
        }

        @media (prefers-reduced-motion: reduce) {
            .st-key-intro_welcome_card,
            .st-key-intro_new_chat_card,
            .st-key-intro_release_history_card,
            .st-key-intro_release_card,
            .st-key-intro_learning_card {
                animation: none !important;
                transform: none !important;
                filter: none !important;
            }
        }

        .st-key-intro_welcome_card,
        .st-key-intro_new_chat_card,
        .st-key-intro_guide_card,
        .st-key-intro_release_card,
        .st-key-intro_release_history_card,
        .st-key-intro_learning_card {
            position: relative;
            isolation: isolate;
            overflow: hidden;
            margin-bottom: 18px;
            padding: 24px 26px;
            border: 1px solid rgba(148, 163, 184, 0.18);
            border-radius: 18px;
            background:
                linear-gradient(180deg, rgba(255, 255, 255, 0.99) 0%,
                rgba(249, 250, 252, 0.96) 100%);
            box-shadow:
                0 18px 46px rgba(15, 23, 42, 0.065),
                0 4px 13px rgba(15, 23, 42, 0.035),
                inset 0 1px 0 rgba(255, 255, 255, 1);
        }

        .st-key-intro_welcome_card::before,
        .st-key-intro_new_chat_card::before,
        .st-key-intro_guide_card::before,
        .st-key-intro_release_card::before,
        .st-key-intro_release_history_card::before,
        .st-key-intro_learning_card::before {
            position: absolute;
            z-index: -1;
            top: 0;
            left: 7%;
            width: 86%;
            height: 1px;
            content: "";
            background: linear-gradient(
                90deg,
                transparent,
                rgba(255, 255, 255, 1) 22%,
                rgba(255, 255, 255, 1) 78%,
                transparent
            );
        }

        .st-key-intro_welcome_card {
            min-height: 230px;
            padding: 34px 34px 30px;
            background:
                radial-gradient(circle at 92% 18%, rgba(245, 27, 63, 0.07), transparent 29%),
                linear-gradient(145deg, #ffffff 0%, #fbfcfd 70%, #fff8f9 100%);
        }

        .st-key-intro_welcome_card::after {
            position: absolute;
            z-index: -1;
            right: -54px;
            bottom: -88px;
            width: 240px;
            height: 240px;
            border: 1px solid rgba(245, 27, 63, 0.09);
            border-radius: 50%;
            content: "";
            box-shadow:
                0 0 0 34px rgba(245, 27, 63, 0.022),
                0 0 0 68px rgba(245, 27, 63, 0.012);
        }

        .st-key-intro_welcome_card .st-key-replay_fce_welcome {
            position: absolute;
            z-index: 3;
            top: 22px;
            right: 24px;
        }

        .st-key-intro_welcome_card .st-key-replay_fce_welcome button {
            min-width: 0 !important;
            min-height: 38px !important;
            padding: 0 15px !important;
            border: 1px solid rgba(148, 163, 184, 0.22) !important;
            border-radius: 11px !important;
            color: #374151 !important;
            background: rgba(255, 255, 255, 0.78) !important;
            box-shadow: 0 5px 14px rgba(15, 23, 42, 0.045) !important;
        }

        .intro-eyebrow {
            margin-bottom: 14px;
            color: #f51b3f;
            font-size: 12px;
            font-weight: 720;
            letter-spacing: 0.12em;
            text-transform: uppercase;
        }

        .intro-hero-title {
            max-width: 720px;
            margin: 0 0 12px;
            color: #0f172a;
            font-size: clamp(34px, 4.1vw, 54px);
            font-weight: 760;
            letter-spacing: -0.035em;
            line-height: 1.04;
        }

        .intro-hero-subtitle {
            margin: 0 0 18px;
            color: #1f2937;
            font-size: 21px;
            font-weight: 680;
            letter-spacing: -0.015em;
        }

        .intro-hero-copy {
            max-width: 760px;
            margin: 0 0 9px;
            color: #4b5563;
            font-size: 15.5px;
            line-height: 1.65;
        }

        .intro-card-heading {
            display: flex;
            align-items: center;
            gap: 11px;
            margin-bottom: 17px;
            color: #111827;
            font-size: 19px;
            font-weight: 720;
            letter-spacing: -0.015em;
        }

        .intro-icon {
            display: inline-flex;
            width: 31px;
            height: 31px;
            align-items: center;
            justify-content: center;
            flex: 0 0 31px;
            border: 1px solid rgba(245, 27, 63, 0.17);
            border-radius: 10px;
            color: #f51b3f;
            background: rgba(255, 246, 248, 0.82);
            font-size: 15px;
            font-weight: 800;
        }

        .intro-mode-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 14px;
        }

        .intro-mode-card {
            min-height: 136px;
            padding: 19px 20px;
            border: 1px solid rgba(148, 163, 184, 0.17);
            border-radius: 15px;
            background: rgba(255, 255, 255, 0.78);
            box-shadow:
                0 9px 22px rgba(15, 23, 42, 0.04),
                inset 0 1px 0 rgba(255, 255, 255, 1);
        }

        .intro-mode-title {
            margin: 0 0 8px;
            color: #111827;
            font-size: 17px;
            font-weight: 700;
        }

        .intro-mode-copy,
        .intro-step-copy,
        .intro-learning-copy {
            color: #596273;
            font-size: 13.5px;
            line-height: 1.55;
        }

        .intro-topic-row {
            display: flex;
            flex-wrap: wrap;
            gap: 7px;
            margin-top: 13px;
        }

        .intro-topic-chip,
        .intro-mode-chip,
        .intro-release-badge,
        .intro-status-badge {
            display: inline-flex;
            align-items: center;
            border: 1px solid rgba(148, 163, 184, 0.17);
            border-radius: 999px;
            background: rgba(248, 250, 252, 0.82);
            color: #596273;
            font-size: 11.5px;
            font-weight: 620;
        }

        .intro-topic-chip {
            padding: 5px 9px;
        }

        .intro-guide-grid {
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 24px;
        }

        .intro-guide-section {
            margin-top: 34px;
            padding-top: 30px;
            border-top: 1px solid rgba(148, 163, 184, 0.2);
        }

        .intro-step {
            position: relative;
            padding-left: 48px;
        }

        .intro-step:not(:last-child)::after {
            position: absolute;
            top: 18px;
            right: -16px;
            width: 24px;
            height: 1px;
            content: "";
            background: rgba(148, 163, 184, 0.42);
        }

        .intro-step-number {
            position: absolute;
            top: 0;
            left: 0;
            display: flex;
            width: 35px;
            height: 35px;
            align-items: center;
            justify-content: center;
            border: 1px solid rgba(245, 27, 63, 0.36);
            border-radius: 50%;
            color: #f51b3f;
            background: #ffffff;
            font-size: 13px;
            font-weight: 750;
            box-shadow: 0 5px 12px rgba(15, 23, 42, 0.04);
        }

        .intro-step-title {
            margin: 1px 0 5px;
            color: #111827;
            font-size: 15px;
            font-weight: 700;
        }

        .intro-release-header,
        .intro-learning-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 14px;
            margin-bottom: 17px;
        }

        .intro-release-header .intro-card-heading,
        .intro-learning-header .intro-card-heading {
            margin-bottom: 0;
        }

        .intro-release-badge,
        .intro-status-badge {
            padding: 6px 10px;
            white-space: nowrap;
        }

        .intro-status-badge {
            border-color: rgba(245, 27, 63, 0.13);
            color: #d91d3f;
            background: rgba(255, 241, 244, 0.88);
        }

        .intro-release-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            border-top: 1px solid rgba(148, 163, 184, 0.14);
            border-left: 1px solid rgba(148, 163, 184, 0.14);
            border-radius: 12px;
            overflow: hidden;
        }

        .intro-release-item {
            padding: 13px 14px;
            border-right: 1px solid rgba(148, 163, 184, 0.14);
            border-bottom: 1px solid rgba(148, 163, 184, 0.14);
            background: rgba(255, 255, 255, 0.42);
            color: #374151;
            font-size: 12.5px;
            line-height: 1.45;
        }

        .intro-release-item strong {
            display: block;
            margin-bottom: 3px;
            color: #111827;
            font-size: 13px;
        }

        .intro-release-note {
            margin: 15px 2px 0;
            color: #667085;
            font-size: 12.5px;
            line-height: 1.55;
        }

        .st-key-intro_release_card,
        .st-key-intro_release_history_card {
            height: 520px;
            margin-bottom: 18px;
        }

        .st-key-intro_release_history_card {
            padding: 24px 20px;
        }

        .intro-history-heading {
            margin-bottom: 5px;
            color: #111827;
            font-size: 16px;
            font-weight: 720;
            letter-spacing: -0.012em;
        }

        .intro-history-copy {
            margin-bottom: 15px;
            color: #7a8494;
            font-size: 11.5px;
            line-height: 1.45;
        }

        .st-key-intro_release_history_card [class*="st-key-intro_release_"] {
            margin-top: 5px;
        }

        .st-key-intro_release_history_card div.stButton > button {
            min-height: 38px !important;
            height: 38px !important;
            justify-content: flex-start !important;
            padding: 7px 5px !important;
            margin: 0 !important;
            border: 0 !important;
            border-radius: 8px !important;
            color: #596273 !important;
            background: transparent !important;
            box-shadow: none !important;
            white-space: nowrap !important;
            font-size: 10.5px !important;
            font-weight: 620 !important;
        }

        .st-key-intro_release_history_card div.stButton > button p {
            width: 100%;
            overflow: hidden;
            white-space: nowrap !important;
            text-overflow: clip;
        }

        .st-key-intro_release_history_card div.stButton > button:hover {
            color: #111827 !important;
            background: rgba(148, 163, 184, 0.07) !important;
        }

        .st-key-intro_release_history_card div.stButton > button[kind="primary"] {
            color: #d91d3f !important;
            background: linear-gradient(
                90deg,
                rgba(245, 27, 63, 0.075),
                rgba(245, 27, 63, 0.012)
            ) !important;
            box-shadow: inset 2px 0 0 #f51b3f !important;
            font-weight: 700 !important;
        }

        .st-key-intro_release_history_card div.stButton > button:disabled {
            color: #a7afbd !important;
            background: transparent !important;
            box-shadow: none !important;
            cursor: default !important;
            opacity: 0.72 !important;
        }

        .st-key-intro_release_history_card div.stButton > button:disabled:hover {
            color: #a7afbd !important;
            background: transparent !important;
        }

        .intro-release-scroll {
            max-height: 402px;
            overflow-y: auto;
            padding-right: 7px;
            scrollbar-color: rgba(148, 163, 184, 0.38) transparent;
            scrollbar-width: thin;
        }

        .intro-release-scroll::-webkit-scrollbar {
            width: 5px;
        }

        .intro-release-scroll::-webkit-scrollbar-track {
            background: transparent;
        }

        .intro-release-scroll::-webkit-scrollbar-thumb {
            border-radius: 999px;
            background: rgba(148, 163, 184, 0.35);
        }

        .intro-release-end {
            width: 42px;
            height: 1px;
            margin: 17px 2px 5px;
            border-radius: 999px;
            background: linear-gradient(
                90deg,
                rgba(245, 27, 63, 0.42),
                rgba(245, 27, 63, 0.04)
            );
        }

        .intro-learning-modes {
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            margin-top: 15px;
        }

        .intro-mode-chip {
            min-width: 78px;
            justify-content: center;
            padding: 8px 13px;
            color: #344054;
            background: rgba(255, 255, 255, 0.76);
            box-shadow: 0 5px 13px rgba(15, 23, 42, 0.035);
        }

        @media (max-width: 760px) {
            .st-key-intro_welcome_card,
            .st-key-intro_new_chat_card,
            .st-key-intro_guide_card,
            .st-key-intro_release_card,
            .st-key-intro_release_history_card,
            .st-key-intro_learning_card {
                width: 100%;
                max-width: 100%;
                min-width: 0;
                padding: 19px 16px;
                border-radius: 16px;
                box-sizing: border-box;
                overflow: hidden;
            }

            .st-key-intro_welcome_card {
                min-height: 0;
                padding-top: 74px;
            }

            .st-key-intro_welcome_card .st-key-replay_fce_welcome {
                top: 18px;
                right: 16px;
            }

            .st-key-intro_welcome_card .st-key-replay_fce_welcome button {
                max-width: calc(100vw - 64px);
                padding-inline: 12px !important;
                font-size: 12px !important;
            }

            .intro-hero-title {
                max-width: 100%;
                font-size: clamp(31px, 9vw, 40px);
                line-height: 1.08;
            }

            .intro-hero-subtitle {
                font-size: 18px;
                line-height: 1.3;
            }

            .intro-hero-copy,
            .intro-mode-copy,
            .intro-step-copy,
            .intro-learning-copy,
            .intro-release-item,
            .intro-release-note {
                max-width: 100%;
                overflow-wrap: anywhere;
            }

            .intro-card-heading {
                align-items: flex-start;
                font-size: 18px;
            }

            .intro-mode-grid,
            .intro-guide-grid,
            .intro-release-grid {
                grid-template-columns: 1fr;
            }

            .intro-step:not(:last-child)::after {
                display: none;
            }

            .intro-release-header,
            .intro-learning-header {
                align-items: flex-start;
                flex-direction: column;
            }

            .intro-topic-chip,
            .intro-mode-chip,
            .intro-release-badge,
            .intro-status-badge {
                max-width: 100%;
                white-space: normal;
                overflow-wrap: anywhere;
            }

            .intro-guide-section {
                margin-top: 26px;
                padding-top: 24px;
            }

            .intro-guide-grid { gap: 20px; }

            .st-key-intro_release_card,
            .st-key-intro_release_history_card {
                height: auto;
                min-height: 0;
            }

            .intro-release-scroll {
                max-height: none;
                overflow: visible;
                padding-right: 0;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    with st.container(key="intro_welcome_card"):
        if st.button("Replay Welcome", key="replay_fce_welcome"):
            st.session_state.fce_static_open = True
            st.session_state.fce_force_open = True
            st.rerun()

        st.markdown(
            """
            <div class="intro-eyebrow">Question Intelligence</div>
            <h1 class="intro-hero-title">Welcome to InI.ai</h1>
            <div class="intro-hero-subtitle">Interrogate n Illustrate</div>
            <p class="intro-hero-copy">
              InI.ai is a Question Engine designed to help users learn through
              structured exploration rather than isolated answers.
            </p>
            <p class="intro-hero-copy">
              The platform is actively being improved and updated on a regular basis.
            </p>
            """,
            unsafe_allow_html=True,
        )

    with st.container(key="intro_new_chat_card"):
        st.markdown(
            """
            <div class="intro-card-heading">
              <span class="intro-icon">↗</span>
              <span>Begin with New Chat</span>
            </div>
            <div class="intro-mode-grid">
              <div class="intro-mode-card">
                <div class="intro-mode-title">Interrogate</div>
                <div class="intro-mode-copy">
                  Generates an Introduction, creates a structured Question Map,
                  and organizes learning from Foundations to Advanced topics.
                </div>
                <div class="intro-topic-row">
                  <span class="intro-topic-chip">Artificial Intelligence</span>
                  <span class="intro-topic-chip">Machine Learning</span>
                  <span class="intro-topic-chip">Data Science</span>
                </div>
              </div>
              <div class="intro-mode-card">
                <div class="intro-mode-title">Illustrate</div>
                <div class="intro-mode-copy">
                  Provides examples and applications for a topic and helps reveal
                  where a concept is used in the real world.
                </div>
                <div class="intro-topic-row">
                  <span class="intro-topic-chip">Neural Networks</span>
                  <span class="intro-topic-chip">Transformers</span>
                  <span class="intro-topic-chip">Reinforcement Learning</span>
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.markdown(
            """
            <div class="intro-guide-section">
              <div class="intro-card-heading">
                <span class="intro-icon">◇</span>
                <span>How InI guides you</span>
              </div>
              <div class="intro-guide-grid">
                <div class="intro-step">
                  <span class="intro-step-number">1</span>
                  <div class="intro-step-title">Ask</div>
                  <div class="intro-step-copy">
                    Start with a topic, question, or idea. InI listens and clarifies.
                  </div>
                </div>
                <div class="intro-step">
                  <span class="intro-step-number">2</span>
                  <div class="intro-step-title">Map</div>
                  <div class="intro-step-copy">
                    See the foundations, mechanisms, applications, and connected questions.
                  </div>
                </div>
                <div class="intro-step">
                  <span class="intro-step-number">3</span>
                  <div class="intro-step-title">Understand</div>
                  <div class="intro-step-copy">
                    Explore deeply with context, examples, and a clear learning path.
                  </div>
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    intro_releases = {
        "v0.1.8": {
            "date": "October 31, 2026",
            "items": (
                ("Google sign-in and private conversations", "Google account sign-in connects conversation ownership to the signed-in user, with an account-aware profile and clearer sign-out controls."),
                ("Durable conversation storage", "PostgreSQL support adds durable hosted conversation storage with verified TLS, pooled transactions, query timeouts, and account-isolation safeguards."),
                ("Account controls", "A refined profile menu opens settings for private chat export and confirmed deletion, alongside a publicly accessible privacy notice."),
                ("Clearer subject choices", "Recognized bare subjects offer explicit learning directions; ambiguous abbreviations ask for clarification before committing to an interpretation."),
                ("A contextual Learning trail", "Compact next-step actions offer worked examples, conceptual connections, and reasoning checks, with a refined route into the Knowledge Structure."),
                ("More dependable answers", "Improved incomplete-answer recovery, restored factual Insight and Technical views and questions, and stronger protection against stale clarification context."),
                ("Bounded science sources", "Reviewed NASA and USGS notes add attributed science grounding with scope limits, expiry guards, and no claim to live hazard information."),
                ("A calmer interface and better continuity", "Refined mobile sign-in, Mukut favicon, sidebar behavior, subject handoffs, stale loading indicators, and conversational name and role handling."),
            ),
            "note": (
                "v0.1.8 brings more deliberate learning choices, account-owned conversations, "
                "and a more dependable path from one question to the next. InI remains in alpha; "
                "these improvements do not imply perfect answers or verified personal identity."
            ),
        },
        "v0.1.7": {
            "date": "September 24, 2026",
            "items": (
                ("Question Curriculum", "A complete subject can now become a navigable learning path of numbered chapters, progressive questions, and focused answers inside New Chat."),
                ("Living subject maps", "Zoomable maps reveal the shape of a subject, while adaptive central cards, readable chapter nodes, and direct chapter navigation preserve clarity at every scale."),
                ("Three learning layers", "Initial Answers, Knowledge Structures, and Question Curricula now serve distinct purposes—from answering one question to exploring a topic or studying an entire subject."),
                ("Progressive response intelligence", "Insight and technical views, prerequisite guidance, in-card questions, clearer response profiles, and stronger knowledge validation make learning paths more deliberate."),
                ("Persistent subject learning", "Question Curricula remain attached to their New Chat conversation, preserve earlier messages, and support resumable chapter, question, and answer navigation."),
                ("Expanded trusted research", "OpenAlex, DOAJ, Europe PMC, and arXiv extend InI's source-aware scholarly discovery while retaining conservative retrieval boundaries."),
                ("More expressive generation", "Unified progress lights, visible thinking states, streamed answers, chapter cards, and question cards make the formation of each response easier to follow."),
                ("A steadier product experience", "Refined the welcome journey, Explore cards, chat history, mobile layouts, hosted controls, transitions, and deployment resilience across fresh and returning sessions."),
            ),
            "note": (
                "v0.1.7 advances InI from mapping questions around a topic to teaching an entire subject "
                "through questions. It connects visual structure, progressive inquiry, persistent learning, "
                "and grounded answers in one coherent Question Engine experience."
            ),
        },
        "v0.1.6": {
            "date": "August 21, 2026",
            "items": (
                ("Trusted knowledge retrieval", "Expanded InI's legitimate external knowledge layer with source-aware educational retrieval and safer capability boundaries."),
                ("More meaningful Knowledge Maps", "Compact maps use clean subject labels, while expanded maps show progressive topics, concrete subtopics, mechanisms, methods, and applications."),
                ("Direct-answer navigation", "Compound questions can identify multiple direct-answer locations with dismissible bubble notifications and clearer movement between matches."),
                ("Stronger topic intelligence", "Improved Topic Profiles, difficulty assessment, compound-query handling, educational routing, and transitions between unrelated subjects."),
                ("Safer conversational continuity", "Reduced false refusals, practical-mode leakage, stale-context contamination, and accidental Question Maps for ordinary conversation."),
                ("A refined New Chat experience", "Polished the landing guidance, topic carousel, responsive typography, input behavior, and visual hierarchy across screen sizes."),
                ("A more useful sidebar", "Redesigned navigation, chat and learning history, project space, profile access, scrolling, timestamps, and responsive sidebar behavior."),
                ("Cross-device reliability", "Improved card icons, Question Map capsules, mobile wrapping, narrow-browser behavior, and layout stability when the sidebar is open."),
            ),
            "note": (
                "v0.1.6 strengthens InI as a learning system rather than merely adding surface features: "
                "knowledge is better grounded, questions are routed more reliably, maps reveal clearer "
                "continuity, and the complete experience behaves more consistently across conversations and devices."
            ),
        },
        "v0.1.5": {
            "date": "July 31, 2026",
            "items": (
                ("Deeper structured responses", "New learning cards connect prerequisites, the user's question, core mechanisms, complete learning loops, and onward journeys."),
                ("Stronger conversation repair", "Improved topic extraction, contextual clarification, corrections, follow-ups, and transitions between casual and learning intent."),
                ("Honest capability boundaries", "InI now communicates uncertainty and unsupported specialist areas instead of overstating what it knows."),
                ("Illustrate, fully realized", "Illustrate now routes correctly, generates concrete examples, streams naturally, and maintains a stable visual handoff while responding."),
                ("Subject-aware Illustrate profiles", "Illustration responses classify the actual learning subject instead of describing the user's interface action."),
                ("Responsive mobile experience", "Stabilized the welcome flow, sidebar, navigation controls, response identity, and compact actions across phone-sized screens."),
                ("A redesigned Introduction", "Glossy cards, animated entrances, interactive release history, clearer onboarding, and a more distinctive application experience."),
                ("A more expressive InI identity", "Animated Mukut, refined welcome presentation, softer surfaces, and consistent response headings strengthen InI's living presence."),
            ),
            "note": (
                "v0.1.5 turns the foundations of v0.1.4 into a more coherent product: "
                "InI communicates more honestly, teaches with greater structure, illustrates "
                "with visible purpose, and behaves more reliably across desktop and mobile."
            ),
        },
        "v0.1.4": {
            "date": "July 17, 2026",
            "items": (
                ("Conversational intelligence", "Greetings, clarifying replies, practical requests, and natural follow-ups."),
                ("Smoother context switching", "Move between casual conversation and learning topics while retaining context."),
                ("Discussion mode", "Explore guided discussion directions before building a Question Map."),
                ("Refined response design", "Cleaner response surfaces, quieter cards, and improved typography and spacing."),
                ("Persistent query history", "Every submitted query remains recorded and easy to revisit."),
                ("Thinking & generation states", "Context-aware indicators keep the active input experience stable."),
                ("First Conversation Experience", "A cinematic welcome flow with replay, smoother pacing, and verified quotations."),
                ("Brand and navigation polish", "A refined InI identity, sidebar, version presentation, and floating controls."),
            ),
            "note": (
                "These changes move InI beyond a static question generator toward a "
                "more natural Question Engine that can clarify intent, hold context, "
                "and guide learning without losing the user."
            ),
        },
        "v0.1.3": {
            "date": "July 10, 2026",
            "items": (
                ("Refined New Chat flow", "A clearer path from a submitted topic to its structured learning response."),
                ("Adaptive topic profiles", "Richer profiles that adjust their fields to the subject being explored."),
                ("Question Map interactions", "More deliberate question selection and smoother introduction controls."),
                ("Visitor privacy isolation", "Conversation records are separated by visitor instead of being shared."),
                ("Local dates and timestamps", "Chat activity reflects each visitor's own local time."),
                ("Learning workspace placeholder", "Reserved for future development and not yet available for testing."),
            ),
            "note": (
                "v0.1.3 established a more dependable learning flow and strengthened "
                "the foundations for private, structured, visitor-specific exploration."
            ),
        },
        "v0.1.2": {
            "date": "June 28, 2026",
            "items": (
                ("Expanded technical coverage", "Broader Question Maps for computer science, hardware, cloud, machine learning, and statistics."),
                ("Stronger topic recognition", "Short technical queries are interpreted more accurately and routed with greater consistency."),
                ("Specific AI subjects preserved", "Topics such as Spatial AI and Constitutional AI retain their precise meaning."),
                ("Ambiguity correction", "Resolved conflicting interpretations such as AMD the company versus the medical condition."),
                ("Interface clarity", "More prominent Interrogate and Illustrate actions and a clearer Introduction experience."),
                ("Visible release identity", "Updated the application label and added a dedicated What's New section."),
            ),
            "note": (
                "v0.1.2 expanded InI's technical vocabulary while improving the "
                "accuracy and consistency of its subject understanding."
            ),
        },
        "v0.1.1": {
            "date": "June 25, 2026",
            "items": (
                ("Stable public deployment", "Aligned the local and live environments around a dependable public release."),
                ("Structured learning workflow", "Established the Topic → Introduction → Question Map → Answer learning journey."),
                ("Improved Question Maps", "Strengthened AI-generated question structure and generation stability."),
                ("Follow-up questions", "Added follow-up generation to continue exploration beyond the initial map."),
                ("Answer continuation", "Supported AI-generated answers with a path for continuing the response."),
                ("Session persistence", "Preserved learning activity across the user's session."),
            ),
            "note": (
                "v0.1.1 established InI's stable foundation as an AI Tutor and "
                "Question Engine built around structured inquiry."
            ),
        },
    }
    if st.session_state.get("intro_release_catalog_version") != "v0.1.8":
        st.session_state.intro_release_catalog_version = "v0.1.8"
        st.session_state.intro_selected_release = "v0.1.8"
    elif st.session_state.get("intro_selected_release") not in intro_releases:
        st.session_state.intro_selected_release = "v0.1.8"

    selected_release = st.session_state.intro_selected_release
    release = intro_releases[selected_release]
    release_items_html = "".join(
        (
            '<div class="intro-release-item">'
            f"<strong>{heading}</strong>{description}"
            "</div>"
        )
        for heading, description in release["items"]
    )

    release_history_col, release_details_col = st.columns([1, 3.2], gap="medium")
    release_slots = (
        "v0.1.9",
        "v0.1.8",
        "v0.1.7",
        "v0.1.6",
        "v0.1.5",
        "v0.1.4",
        "v0.1.3",
        "v0.1.2",
        "v0.1.1",
    )

    with release_history_col:
        with st.container(key="intro_release_history_card", height="stretch"):
            st.markdown(
                """
                <div class="intro-history-heading">Release History</div>
                <div class="intro-history-copy">Select a version to view its release details.</div>
                """,
                unsafe_allow_html=True,
            )
            for version in release_slots:
                is_released = version in intro_releases
                if version == "v0.1.8":
                    button_label = f"{version}  ·  Current"
                elif not is_released:
                    button_label = f"{version}  ·  Unreleased"
                else:
                    button_label = version
                if st.button(
                    button_label,
                    key=f"intro_release_{version.replace('.', '_')}",
                    type="primary" if version == selected_release else "secondary",
                    width="stretch",
                    disabled=not is_released,
                ):
                    st.session_state.intro_selected_release = version
                    st.rerun()

    with release_details_col:
        with st.container(key="intro_release_card", height="stretch"):
            st.markdown(
                f"""
                <div class="intro-release-header">
                  <div class="intro-card-heading">
                    <span class="intro-icon">✦</span>
                    <span>What's New in {selected_release}</span>
                  </div>
                  <span class="intro-release-badge">Released {release["date"]}</span>
                </div>
                <div class="intro-release-scroll">
                  <div class="intro-release-grid">
                    {release_items_html}
                  </div>
                  <p class="intro-release-note">{release["note"]}</p>
                  <div class="intro-release-end" aria-hidden="true"></div>
                </div>
                """,
                unsafe_allow_html=True,
            )

    with st.container(key="intro_learning_card"):
        st.markdown(
            """
            <div class="intro-learning-header">
              <div class="intro-card-heading">
                <span class="intro-icon">◫</span>
                <span>My New Learning</span>
              </div>
              <span class="intro-status-badge">Not available</span>
            </div>
            <div class="intro-learning-copy">
              My New Learning has not entered development yet and is not ready
              for testing. Use New Chat for the currently available experience.
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.caption("Thank you to arXiv for use of its open access interoperability.")

def page_new_chat() -> None:
    update_window_active = _new_chat_update_window_active()
    update_dismissed_key = f"_nc_update_dismissed_{NEW_CHAT_UPDATE_VERSION}"
    force_update_open = update_window_active and (
        show_update
        or st.session_state.get("_nc_force_update_version")
        == NEW_CHAT_UPDATE_VERSION
    )
    update_is_visible = update_window_active and (
        force_update_open
        or not st.session_state.get(update_dismissed_key, False)
    )

    if st.session_state.pop("_nc_prefill_subject_prompt", False):
        st.session_state["chat_top_topic_input"] = "Teach me biology as a subject"
    if "chat_answers" not in st.session_state:
        st.session_state.chat_answers = {}
    if "chat_open_questions" not in st.session_state:
        st.session_state.chat_open_questions = set()
    if "chat_visited_questions" not in st.session_state:
        st.session_state.chat_visited_questions = set()
    if "chat_intro" not in st.session_state:
        st.session_state.chat_intro = ""
    if "chat_followups" not in st.session_state:
        st.session_state.chat_followups = {}
    if "chat_seed_done" not in st.session_state:
        st.session_state.chat_seed_done = ""

    if "chat_branch_answers" not in st.session_state:
        st.session_state.chat_branch_answers = []

    def _session_has_existing_root() -> bool:
        return any([
            st.session_state.chat_root_interrogate,
            st.session_state.chat_root_illustrate,
            st.session_state.chat_root_intro,
            st.session_state.chat_root_direct_answer,
            st.session_state.chat_root_answers,
        ])

    def _session_has_existing_timeline() -> bool:
        """Treat curriculum-only chats as real conversations, not blank sessions."""
        return _session_has_existing_root() or bool(
            st.session_state.chat_branch_answers
        )

    def _latest_response_mode() -> str:
        branches = st.session_state.chat_branch_answers or []
        if branches:
            item = branches[-1]
            if isinstance(item, dict):
                if item.get("kind") != "direct":
                    return str(item.get("kind") or "question_map").strip().lower()
                payload = item.get("direct_answer") or {}
                if isinstance(payload, dict):
                    return str(payload.get("response_mode") or "").strip().lower()
        payload = st.session_state.chat_direct_answer
        if isinstance(payload, dict):
            return str(payload.get("response_mode") or "").strip().lower()
        return ""

    def _append_interrogate_branch(
        topic_text: str,
        data: Dict[str, Any],
        intro: str,
        *,
        hide_user_topic: bool = False,
        prompt_text: str = "",
    ) -> None:
        st.session_state.chat_branch_answers.append(
            {
                "kind": "interrogate",
                "topic": topic_text,
                "prompt": (_submitted_text() or prompt_text or topic_text).strip(),
                "hide_user_topic": hide_user_topic,
                "interrogate": data,
                "intro": intro,
                "answers": {},
                "followups": {},
                "open_questions": [],
                "visited_questions": [],
                "ts": now_label(),
            }
        )
        st.session_state._nc_scroll_to_latest_response = True
        # typed ordinary follow-up topic: keep in chat timeline only, not popup FUQ list
        pass

    def _append_illustrate_branch(topic_text: str, data: Dict[str, Any]) -> None:
        st.session_state.chat_branch_answers.append(
            {
                "kind": "illustrate",
                "topic": topic_text,
                "illustrate": data,
                "_stream_pending": True,
                "ts": now_label(),
            }
        )
        st.session_state._nc_scroll_to_latest_response = True
        # typed ordinary follow-up topic: keep in chat timeline only, not popup FUQ list
        pass
    
    def _append_direct_branch(topic_text: str, answer_payload: Dict[str, Any], kind: str = "fuq") -> None:
        st.session_state.chat_branch_answers.append(
            {
                "kind": "direct",
                "topic": topic_text,
                "direct_answer": answer_payload,
                "ts": now_label(),
            }
        )
        st.session_state._nc_scroll_to_latest_response = True
        # typed ordinary follow-up topic: keep in chat timeline only, not popup CTA/FUQ list
        pass


    def _append_nc_message(topic_text: str, answer_payload: Dict[str, Any], kind: str = "direct") -> None:
        st.session_state.chat_branch_answers.append(
            {
                "kind": kind,
                "topic": (topic_text or "").strip(),
                "direct_answer": answer_payload,
                "ts": now_label(),
            }
        )
        st.session_state._nc_scroll_to_latest_response = True

    




    def _run_new_chat_direct_followup(topic_text: str) -> None:
        if not topic_text.strip():
            return
        capability_boundary = assess_capability(topic_text)
        if capability_boundary:
            _run_new_chat_interrogate(topic_text, show_spinner=False)
            return
        try:
            current_sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid
            with st.spinner("Generating details... please wait."):
                resp = fetch_study(topic_text.strip(), mode="focused")
                answer = normalize_whitespace_for_readability(
                    normalize_mojibake(resp.get("answer", "") or "")
                ).strip() or "No answer generated."
                followups = resp.get("followups") or []

                st.session_state.chat_direct_answer = {
                    "prompt": topic_text.strip(),
                    "text": answer,
                    "incomplete": bool(resp.get("incomplete")),
                    "stop_reason": resp.get("stop_reason") or None,
                    "mode": "focused",
                    "followups": followups,
                    "ts": now_label()
                }
                _append_chat_branch(topic_text.strip(), "cta")
                _persist_new_chat_session(current_sid)
            st.rerun()
        except Exception as e:
            st.error(f"Error calling /study/ai: {e}")

    def _run_new_chat_branch_interrogate(topic_text: str) -> None:
        if not topic_text.strip():
            return

        current_sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid

        with st.spinner("Generating question map... may take some time."):
            data = fetch_interrogate(topic_text.strip())
            if str(data.get("intent") or "").strip().lower() == "unsupported_learning_topic":
                explicit_learning_fallback = bool(
                    re.match(
                        r"^(?:what|why|how|when|where|which)\s+|"
                        r"^(?:explain|compare|describe|define|teach)\b",
                        re.sub(r"\s+", " ", topic_text.casefold()).strip(),
                    )
                )
                if explicit_learning_fallback:
                    question_limit = question_intelligence_limit(topic_text)
                    direct_resp = fetch_study_full(
                        topic_text.strip(), mode="clear", max_rounds=1
                    )
                    followups = fallback_learning_questions(
                        topic_text.strip(), limit=question_limit
                    )
                    _append_direct_branch(
                        topic_text.strip(),
                        {
                            "prompt": topic_text.strip(),
                            "text": (direct_resp.get("answer") or "").strip()
                            or (data.get("reply") or "No answer generated.").strip(),
                            "incomplete": bool(direct_resp.get("incomplete")),
                            "stop_reason": direct_resp.get("stop_reason") or None,
                            "mode": "clear",
                            "followups": followups,
                            "intent": "topic_explore",
                            "should_answer_direct": True,
                            "response_mode": "standard",
                            "context_intent": "learning",
                            "show_followups": True,
                            "question_intelligence": True,
                            "question_intelligence_count": len(followups),
                            "needs_clarification": False,
                            "suppress_profile": False,
                            "knowledge_structure_available": True,
                            "knowledge_structure_topic": (
                                data.get("topic") or topic_text.strip()
                            ),
                            "ks_suitability": assess_ks_suitability(
                                topic_text.strip(),
                                {"categories": {"fallback": followups}},
                            ),
                            "ts": now_label(),
                        },
                        "direct",
                    )
                    _persist_new_chat_session(current_sid)
                    return
            intro_resp = fetch_study_full(
                topic_text.strip(),
                mode="intro",
                max_rounds=0,
                profile_context=data.get("topic_profile"),
            )
            intro = intro_resp.get("answer", "").strip()
            _append_interrogate_branch(topic_text.strip(), data, intro)
            _persist_new_chat_session(current_sid)

    def _run_new_chat_branch_illustrate(
        topic_text: str,
        show_spinner: bool = True,
    ) -> None:
        if not topic_text.strip():
            return

        current_sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid

        spinner_context = (
            st.spinner("Generating illustrations... please wait.")
            if show_spinner
            else nullcontext()
        )
        with spinner_context:
            data = fetch_illustrate(topic_text.strip())
            _append_illustrate_branch(topic_text.strip(), data)
            _persist_new_chat_session(current_sid)

    def _profile_for_response(
        prompt: str,
        payload: Optional[Dict[str, Any]] = None,
        mode_override: str = "",
    ) -> list[tuple[str, str]]:
        info = payload if isinstance(payload, dict) else {}
        baseline = build_response_profile(
            info.get("profile_prompt") or prompt,
            intent=info.get("intent") or "",
            response_mode=mode_override or info.get("response_mode") or "",
            context_intent=info.get("context_intent") or "",
        )
        generated_profile = info.get("topic_profile")
        if isinstance(generated_profile, dict):
            query = str(info.get("profile_prompt") or prompt)
            normalized = normalize_topic_profile(generated_profile, query)
            name_type = next(
                (value for label, value in baseline if label == "Name type"),
                "Learning topic",
            )
            return [("Name type", name_type), *normalized.items()]
        return baseline

    def _render_simple_response(
        response_card_key: str,
        text: str,
        ts: str,
        followups: Optional[List[str]] = None,
        clarification_ctas: bool = False,
        stream_response: bool = False,
        topic_profile: Optional[List[tuple[str, str]]] = None,
        compact_profile: bool = False,
        clarification_title: str = "",
        response_payload: Optional[Dict[str, Any]] = None,
        stream_follow: bool = False,
    ) -> None:
        payload_info = response_payload if isinstance(response_payload, dict) else {}
        profile_source = str(
            payload_info.get("profile_prompt")
            or payload_info.get("prompt")
            or ""
        ).strip()
        text = normalize_response_accuracy(text, profile_source)
        if followups:
            followups = [
                normalize_response_accuracy(str(item), profile_source).replace(
                    "Cross-Industry Standard Process for Data Mining (CRISP-DM)",
                    "CRISP-DM",
                )
                for item in followups
            ]
        response_icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
        response_icon_data = base64.b64encode(
            response_icon_path.read_bytes()
        ).decode("ascii")

        # Topic Profile is a permanent companion to every ordinary InI
        # response.  Resolve it here—not in individual routes—so a casual,
        # direct, practical, illustrated, or later response cannot silently
        # suppress it.  Full Knowledge Structures use their own composition.
        is_knowledge_structure = bool(
            payload_info.get("knowledge_structure_rendered")
            or payload_info.get("response_mode") == "knowledge_structure"
        )
        is_meaning_check = payload_info.get("intent") == "abbreviation_clarification"
        if is_meaning_check or payload_info.get("intent") == "learning_trail":
            topic_profile = None
            compact_profile = False
        elif not is_knowledge_structure:
            if not topic_profile and profile_source:
                topic_profile = _profile_for_response(
                    profile_source,
                    payload_info,
                )
            compact_profile = bool(topic_profile)

        with st.container(
            horizontal=True,
            vertical_alignment="top",
            gap="small",
            key=f"{response_card_key}_row",
        ):
            st.markdown(
                f'<img class="ini-response-avatar" '
                f'src="data:image/png;base64,{response_icon_data}" '
                f'alt="InI">',
                unsafe_allow_html=True,
            )

            with st.container(border=False, key=response_card_key):
                if clarification_ctas or stream_response:
                    st.markdown('<span class="ini-carm-response-surface"></span>', unsafe_allow_html=True)

                def _render_response_copy() -> None:
                    layered_answer = bool(
                        isinstance(response_payload, dict)
                        and response_payload.get("question_intelligence")
                    )
                    if layered_answer:
                        st.markdown(
                            '<span class="ini-layered-answer-surface"></span>',
                            unsafe_allow_html=True,
                        )
                        view_topic, view_profile = view_request(response_payload, topic_profile)
                        view_identity = (view_topic, view_profile.get("Subject"), view_profile.get("Broad field"))
                        answer_views_key = f"{response_card_key}_answer_views_{view_identity!r}"
                        answer_views = st.session_state.setdefault(
                            answer_views_key,
                            {},
                        )
                        persisted_views = response_payload.get("answer_views")
                        legacy_emphasis = response_payload.get("answer_emphasis_version") != 1
                        saved_identity = response_payload.get("view_identity")
                        if legacy_emphasis or (saved_identity != list(view_identity) and (
                                saved_identity or abbreviation_clarification(response_payload.get("prompt", "")))):
                            answer_views.clear()
                            persisted_views = {}
                            response_payload["answer_views"] = {}
                            response_payload["answer_emphasis_version"] = 1
                        response_payload["view_identity"] = list(view_identity)
                        if isinstance(persisted_views, dict):
                            for view_name, view_text in persisted_views.items():
                                if str(view_text or "").strip():
                                    answer_views.setdefault(
                                        str(view_name),
                                        normalize_response_accuracy(
                                            str(view_text).strip(),
                                            profile_source,
                                        ),
                                    )
                        for view_name, view_text in list(answer_views.items()):
                            answer_views[view_name] = normalize_response_accuracy(
                                str(view_text or "").strip(),
                                profile_source,
                            )
                        # Each tab uses its own generated, emphasis-aware view;
                        # the original response is not a substitute for either.

                        def _render_layered_answer(
                            view_name: str,
                            answer_text: str,
                        ) -> None:
                            answer_text = answer_markdown(answer_text)
                            lettered_points = re.findall(
                                r"(?<!\w)\(([a-z])\)\s+",
                                answer_text,
                                flags=re.IGNORECASE,
                            )
                            if len(lettered_points) >= 2:
                                answer_text = re.sub(
                                    r"\s*(?<!\w)\(([a-z])\)\s+",
                                    r"\n\n&nbsp;&nbsp;&nbsp;**\1.** ",
                                    answer_text,
                                    flags=re.IGNORECASE,
                                )
                                answer_text = re.sub(
                                    r"(?<=\.)\s+(Also|Finally),",
                                    r"\n\n\1,",
                                    answer_text,
                                )
                            streamed_views = st.session_state.setdefault(
                                "_ini_layered_answer_streamed",
                                set(),
                            )
                            stream_key = (
                                f"{response_card_key}:{view_name}:"
                                f"{len(answer_text)}"
                            )
                            if stream_key in streamed_views:
                                st.markdown(answer_text)
                                return

                            def _answer_text_stream():
                                # Keep the prose visibly forming instead of
                                # flashing onto the card in large, fast chunks.
                                for offset in range(0, len(answer_text), 2):
                                    yield answer_text[offset : offset + 2]
                                    time.sleep(0.012)

                            st.iframe(
                                f"""
                                <script>
                                (() => {{
                                  try {{
                                    const doc = window.parent.document;
                                    const win = doc.defaultView || window.parent;
                                    const response = doc.querySelector(
                                      '.st-key-{response_card_key}'
                                    );
                                    if (!response) return;

                                    const previous = win.__iniAnswerStreamFollow;
                                    previous?.stop?.();
                                    const panel = window.frameElement?.closest('[role="tabpanel"]');
                                    if (!panel) return;

                                    const state = {{ observer: null, frame: 0, key: '{stream_key}', stopped: false }};
                                    state.stop = () => {{
                                      state.stopped = true;
                                      state.observer?.disconnect();
                                      if (state.frame) win.cancelAnimationFrame(state.frame);
                                      doc.removeEventListener('click', onTabClick, true);
                                    }};
                                    const onTabClick = (event) => {{
                                      if (event.target.closest?.('[role="tab"]')) state.stop();
                                    }};
                                    doc.addEventListener('click', onTabClick, true);
                                    window.addEventListener('pagehide', state.stop, {{ once: true }});
                                    const follow = () => {{
                                      state.frame = 0;
                                      if (state.stopped || !panel.isConnected || panel.hidden) return;
                                      const text = panel.querySelector('[data-testid="stMarkdownContainer"]');
                                      if (!text) return;
                                      const scrollers = [
                                        doc.scrollingElement,
                                        doc.documentElement,
                                        doc.body,
                                        doc.querySelector('[data-testid="stAppViewContainer"]'),
                                        doc.querySelector('[data-testid="stMain"]'),
                                        doc.querySelector('.main')
                                      ].filter(Boolean);
                                      for (const scroller of [...new Set(scrollers)]) {{
                                        if (scroller.scrollHeight <= scroller.clientHeight + 20) continue;
                                        const bottom = text.getBoundingClientRect().bottom
                                          - scroller.getBoundingClientRect().top
                                          + scroller.scrollTop
                                          - scroller.clientHeight
                                          + 110;
                                        scroller.scrollTo({{
                                          top: Math.max(0, bottom),
                                          behavior: 'auto'
                                        }});
                                      }}
                                    }};
                                    const schedule = () => {{
                                      if (!state.stopped && !state.frame) state.frame = win.requestAnimationFrame(follow);
                                    }};
                                    state.observer = new win.MutationObserver(schedule);
                                    state.observer.observe(panel, {{
                                      childList: true,
                                      subtree: true,
                                      characterData: true
                                    }});
                                    win.__iniAnswerStreamFollow = state;
                                    schedule();
                                  }} catch (err) {{}}
                                }})();
                                </script>
                                """,
                                height=1,
                                tab_index=-1,
                            )
                            st.write_stream(_answer_text_stream())
                            streamed_views.add(stream_key)
                            st.iframe(
                                f"""
                                <script>
                                (() => {{
                                  const returnToAnswerStart = () => {{
                                    try {{
                                      const doc = window.parent.document;
                                      const win = doc.defaultView || window.parent;
                                      const follower = win.__iniAnswerStreamFollow;
                                      if (!follower || follower.key !== '{stream_key}' || follower.stopped) return;
                                      follower.stop();
                                      delete win.__iniAnswerStreamFollow;
                                      const response = doc.querySelector('.st-key-{response_card_key}');
                                      if (!response) return;
                                      response.style.scrollMarginTop = '82px';
                                      response.scrollIntoView({{
                                        block: 'start',
                                        inline: 'nearest',
                                        behavior: 'auto'
                                      }});
                                    }} catch (err) {{}}
                                  }};
                                  requestAnimationFrame(returnToAnswerStart);
                                }})();
                                </script>
                                """,
                                height=1,
                                tab_index=-1,
                            )

                        answer_tabs_key = f"{response_card_key}_answer_tabs"
                        if st.session_state.get(answer_tabs_key) == "Understand":
                            st.session_state[answer_tabs_key] = "Insight"
                        clear_tab, technical_tab = st.tabs(
                            ["Insight", "Technical"],
                            key=answer_tabs_key,
                            on_change="rerun",
                        )
                        if clear_tab.open:
                            with clear_tab:
                                if not answer_views.get("clear"):
                                    with st.spinner("Shaping a clear explanation..."):
                                        clear_response = fetch_study_full(
                                            view_topic,
                                            profile_context=view_profile,
                                            mode="clear",
                                            max_rounds=1,
                                        )
                                    answer_views["clear"] = str(
                                        clear_response.get("answer") or ""
                                    ).strip() or text
                                    response_payload["answer_views"] = dict(
                                        answer_views
                                    )
                                    active_sid = (
                                        st.session_state.chat_active_id
                                        or st.session_state.chat_loaded_sid
                                    )
                                    if active_sid:
                                        _persist_new_chat_session(active_sid)
                                _render_layered_answer(
                                    "clear",
                                    answer_views["clear"],
                                )
                        if technical_tab.open:
                            with technical_tab:
                                if not answer_views.get("technical"):
                                    with st.spinner("Building the technical explanation..."):
                                        technical_response = fetch_study_full(
                                            view_topic,
                                            profile_context=view_profile,
                                            mode="technical",
                                            max_rounds=1,
                                        )
                                    answer_views["technical"] = str(
                                        technical_response.get("answer") or ""
                                    ).strip() or text
                                    response_payload["answer_views"] = dict(
                                        answer_views
                                    )
                                    active_sid = (
                                        st.session_state.chat_active_id
                                        or st.session_state.chat_loaded_sid
                                    )
                                    if active_sid:
                                        _persist_new_chat_session(active_sid)
                                _render_layered_answer(
                                    "technical",
                                    answer_views["technical"],
                                )
                    elif clarification_ctas:
                        st.markdown(text)
                    elif stream_response:
                        stream_text = re.sub(
                            r"(?m)^(Immediate intent|Start here|Explore next)\s*",
                            r"### \1\n\n",
                            text,
                        )
                        streamed_keys = st.session_state.setdefault("_carm_streamed_responses", set())
                        stream_key = f"{response_card_key}:{ts}:{len(stream_text)}"
                        if stream_key not in streamed_keys:
                            if stream_follow:
                                st.iframe(
                                    f"""
                                    <script>
                                    (() => {{
                                      try {{
                                        const doc = window.parent.document;
                                        const win = doc.defaultView || window.parent;
                                        const responseSelector =
                                          '.st-key-{response_card_key}';
                                        const response =
                                          doc.querySelector(responseSelector);
                                        if (!response) return;

                                        const previous = win.__iniIllustrateStreamFollow;
                                        if (previous?.observer) previous.observer.disconnect();
                                        if (previous?.frame) cancelAnimationFrame(previous.frame);

                                        const handoff = doc.getElementById(
                                          'ini-illustrate-stream-handoff'
                                        );
                                        const state = {{
                                          observer: null,
                                          frame: 0,
                                          handedOff: false,
                                          response,
                                          responseSelector,
                                          baselineVisibleExampleCount: Number(
                                            handoff?.dataset
                                              ?.baselineVisibleExampleCount || 0
                                          ),
                                          baselineTextLength: response.textContent.length
                                        }};
                                        const follow = () => {{
                                          state.frame = 0;
                                          const scrollers = [
                                            doc.scrollingElement,
                                            doc.documentElement,
                                            doc.body,
                                            doc.querySelector('[data-testid="stAppViewContainer"]'),
                                            doc.querySelector('[data-testid="stMain"]'),
                                            doc.querySelector('.main')
                                          ].filter(Boolean);

                                          for (const scroller of [...new Set(scrollers)]) {{
                                            if (scroller.scrollHeight <= scroller.clientHeight + 20) continue;
                                            const bottom = response.getBoundingClientRect().bottom
                                              - scroller.getBoundingClientRect().top
                                              + scroller.scrollTop
                                              - scroller.clientHeight
                                              + 110;
                                            scroller.scrollTo({{
                                              top: Math.max(0, bottom),
                                              behavior: 'auto'
                                            }});
                                          }}
                                        }};
                                        const schedule = (fromMutation = false) => {{
                                          const visibleExampleCount = (
                                            doc.body.innerText.match(
                                              /Example\\s*1\\b/gi
                                            ) || []
                                          ).length;
                                          const responseTextStarted =
                                            visibleExampleCount >
                                            state.baselineVisibleExampleCount;
                                          if (
                                            fromMutation
                                            && responseTextStarted
                                            && !state.handedOff
                                          ) {{
                                            handoff?.remove();
                                            state.handedOff = true;
                                          }}
                                          if (!state.frame) state.frame = requestAnimationFrame(follow);
                                        }};

                                        state.observer = new win.MutationObserver(
                                          () => schedule(true)
                                        );
                                        state.observer.observe(response, {{
                                          childList: true,
                                          subtree: true,
                                          characterData: true
                                        }});
                                        win.__iniIllustrateStreamFollow = state;
                                        schedule(false);
                                      }} catch (err) {{}}
                                    }})();
                                    </script>
                                    """,
                                    height=1,
                                    tab_index=-1,
                                )

                            def _carm_text_stream():
                                for offset in range(0, len(stream_text), 2):
                                    yield stream_text[offset:offset + 2]
                                    time.sleep(0.012)

                            st.write_stream(_carm_text_stream())
                            streamed_keys.add(stream_key)
                            st.iframe(
                                f"""
                                <script>
                                (() => {{
                                  const returnToAnswerStart = () => {{
                                    try {{
                                      const doc = window.parent.document;
                                      const response = doc.querySelector('.st-key-{response_card_key}');
                                      if (!response) return;
                                      response.style.scrollMarginTop = '82px';
                                      response.scrollIntoView({{
                                        block: 'start',
                                        inline: 'nearest',
                                        behavior: 'auto'
                                      }});
                                    }} catch (err) {{}}
                                  }};
                                  requestAnimationFrame(returnToAnswerStart);
                                  setTimeout(returnToAnswerStart, 250);
                                  setTimeout(returnToAnswerStart, 1400);
                                  setTimeout(returnToAnswerStart, 3200);
                                  setTimeout(returnToAnswerStart, 5200);
                                  setTimeout(returnToAnswerStart, 8000);
                                  setTimeout(returnToAnswerStart, 12000);
                                }})();
                                </script>
                                """,
                                height=1,
                                tab_index=-1,
                            )
                            if stream_follow:
                                st.iframe(
                                    """
                                    <script>
                                    (() => {
                                      try {
                                        const doc = window.parent.document;
                                        const win = doc.defaultView || window.parent;

                                        const returnToQuery = () => {
                                          const queries = doc.querySelectorAll('.nc-user-bubble');
                                          const query = queries[queries.length - 1];
                                          if (query) {
                                            const scrollers = [
                                              doc.scrollingElement,
                                              doc.documentElement,
                                              doc.body,
                                              doc.querySelector('[data-testid="stAppViewContainer"]'),
                                              doc.querySelector('[data-testid="stMain"]'),
                                              doc.querySelector('.main')
                                            ].filter(Boolean);
                                            for (const scroller of [...new Set(scrollers)]) {
                                              if (scroller.scrollHeight <= scroller.clientHeight + 20) continue;
                                              const top = query.getBoundingClientRect().top
                                                - scroller.getBoundingClientRect().top
                                                + scroller.scrollTop
                                                - 82;
                                              scroller.scrollTo({
                                                top: Math.max(0, top),
                                                behavior: 'smooth'
                                              });
                                            }
                                          }
                                        };

                                        const finishHandoff = (attempt = 0) => {
                                          const state =
                                            win.__iniIllustrateStreamFollow;
                                          const visibleExampleCount = (
                                            doc.body.innerText.match(
                                              /Example\\s*1\\b/gi
                                            ) || []
                                          ).length;
                                          const textIsVisible = Boolean(
                                            state
                                            && visibleExampleCount >
                                              state.baselineVisibleExampleCount
                                          );
                                          if (!textIsVisible && attempt < 1200) {
                                            setTimeout(
                                              () => finishHandoff(attempt + 1),
                                              50
                                            );
                                            return;
                                          }

                                          if (state?.observer) {
                                            state.observer.disconnect();
                                          }
                                          if (state?.frame) {
                                            cancelAnimationFrame(state.frame);
                                          }
                                          delete win.__iniIllustrateStreamFollow;
                                          doc.getElementById(
                                            'ini-illustrate-stream-handoff'
                                          )?.remove();

                                          // Re-apply the final reading position
                                          // once Streamlit's remaining layout
                                          // has settled.
                                          setTimeout(returnToQuery, 180);
                                          setTimeout(returnToQuery, 950);
                                        };
                                        finishHandoff();
                                      } catch (err) {}
                                    })();
                                    </script>
                                    """,
                                    height=1,
                                    tab_index=-1,
                                )
                        else:
                            st.markdown(stream_text)
                    else:
                        st.markdown(text)

                human_guided_ia = bool(
                    isinstance(response_payload, dict)
                    and response_payload.get("question_intelligence")
                )
                response_prompt = str(
                    (response_payload or {}).get("prompt") or ""
                ).strip()
                guidance_seed = (
                    f"{response_prompt}|{response_card_key}|{ts or 'response'}"
                )
                if human_guided_ia:
                    st.markdown(initial_answer_opening(guidance_seed))

                if topic_profile and compact_profile:
                    reply_col, profile_col = st.columns(
                        [1.55, 1],
                        gap="medium",
                        vertical_alignment="top",
                    )
                    with reply_col:
                        st.markdown(
                            '<span class="ini-casual-response-copy"></span>',
                            unsafe_allow_html=True,
                        )
                        _render_response_copy()
                    with profile_col:
                        render_topic_profile(topic_profile, compact=True)
                        if human_guided_ia and not is_knowledge_structure and response_prompt:
                            render_lineage(response_card_key, response_prompt, topic_profile, text,
                                           payload_info.get("knowledge_structure_data") or {})
                else:
                    if topic_profile:
                        render_topic_profile(topic_profile)
                    _render_response_copy()

                if (
                    isinstance(response_payload, dict)
                    and response_payload.get("intent") == "continue_discussion"
                ):
                    state = st.session_state.get("chat_active_discussion")
                    questions = (
                        list(state.get("questions") or [])[:3]
                        if isinstance(state, dict)
                        else []
                    )
                    for index, question in enumerate(questions):
                        if st.button(
                            f"{index + 1}. {question}",
                            key=f"discussion_question_{state.get('set_number', 1)}_{index}",
                            width="stretch",
                        ):
                            _queue_new_chat_request(str(index + 1), "interrogate")

                if followups:
                    if clarification_ctas:
                        if not (
                            isinstance(response_payload, dict)
                            and response_payload.get("hide_clarification_title")
                        ):
                            render_nc_section_title(
                                clarification_title or "Choose the application"
                            )
                        with st.container(horizontal=True, gap="small"):
                            for index, followup in enumerate(followups):
                                label = next(
                                    (
                                        name
                                        for name in ("Codex", "VS Code", "Claude Desktop", "Cursor")
                                        if name in followup
                                    ),
                                    followup,
                                )
                                if st.button(
                                    label,
                                    key=f"{response_card_key}_clarification_cta_{index}",
                                    width="content",
                                ):
                                    _queue_new_chat_request(followup, "interrogate")
                    else:
                        progressive_questions = bool(
                            isinstance(response_payload, dict)
                            and response_payload.get("question_intelligence")
                        )
                        if progressive_questions:
                            cleaned_questions = []
                            seen_questions = set()
                            for question in followups:
                                cleaned = clean_followup_text(question)
                                cleaned = contextualize_learning_question(cleaned, profile_source)
                                dedupe_key = re.sub(
                                    r"\s+", " ", cleaned.casefold()
                                ).strip()
                                if cleaned and dedupe_key not in seen_questions:
                                    seen_questions.add(dedupe_key)
                                    cleaned_questions.append(cleaned)

                            visible_key = (
                                f"{response_card_key}_question_intelligence_visible"
                            )
                            visible_count = int(
                                st.session_state.get(visible_key, 3)
                            )
                            visible_count = min(
                                max(3, visible_count), len(cleaned_questions)
                            )
                            inline_answers_key = (
                                f"{response_card_key}_question_intelligence_answers_v2_{profile_source}"
                            )
                            inline_answers = st.session_state.setdefault(
                                inline_answers_key, {}
                            )
                            with st.container(
                                key=f"ini_qi_panel_{response_card_key}",
                                border=False,
                                width="stretch",
                                gap="small",
                            ):
                                with st.container(
                                    horizontal=True,
                                    horizontal_alignment="distribute",
                                    vertical_alignment="top",
                                    gap="medium",
                                ):
                                    with st.container(width="stretch"):
                                        st.markdown(
                                            related_questions_bridge(
                                                guidance_seed,
                                                len(cleaned_questions),
                                            )
                                        )
                                    with st.container(width="content"):
                                        hide_inline_answers = st.toggle(
                                            "Hide answers",
                                            key=(
                                                f"{response_card_key}_"
                                                "question_intelligence_hide_answers"
                                            ),
                                            value=False,
                                        )
                                for question_index, question in enumerate(
                                    cleaned_questions[:visible_count], start=1
                                ):
                                    question_clicked = False
                                    with st.container(
                                        key=(
                                            f"ini_qi_card_{response_card_key}_"
                                            f"{question_index}"
                                        ),
                                        border=True,
                                        width="content",
                                        gap="xsmall",
                                    ):
                                        question_clicked = st.button(
                                            f"{question_index}. {response_strategy.learning_question_label(question, profile_source)}",
                                            key=(
                                                f"ini_qi_question_{response_card_key}_"
                                                f"{question_index}"
                                            ),
                                            type="tertiary",
                                            width="content",
                                        )
                                    if (
                                        question_clicked
                                        and question not in inline_answers
                                    ):
                                        with st.spinner("Answering..."):
                                            inline_response = fetch_study_full(
                                                contextualize_learning_question(question, profile_source),
                                                mode="focused",
                                                max_rounds=0,
                                                profile_context={"Subject": profile_source},
                                            )
                                        inline_answer = str(
                                            inline_response.get("answer") or ""
                                        ).strip()
                                        inline_answers[question] = (
                                            inline_answer
                                            or "I could not complete this answer. Please try again."
                                        )

                                    if (
                                        question in inline_answers
                                        and not hide_inline_answers
                                    ):
                                        with st.container(
                                            key=(
                                                "ini_qi_answer_card_"
                                                f"{response_card_key}_{question_index}"
                                            ),
                                            border=True,
                                            width="stretch",
                                            gap=None,
                                        ):
                                            st.markdown(inline_answers[question])
                                if visible_count < len(cleaned_questions):
                                    if st.button(
                                        "See more",
                                        key=f"ini_qi_more_{response_card_key}",
                                        type="tertiary",
                                        width="content",
                                    ):
                                        st.session_state[visible_key] = min(
                                            6 if visible_count < 6 else 9,
                                            len(cleaned_questions),
                                        )
                                        st.rerun()
                        else:
                            render_nc_section_title("Suggested Follow-ups")
                            render_followup_links(
                                "chat",
                                followups,
                                st.session_state.chat_active_id,
                            )

                if (
                    isinstance(response_payload, dict)
                    and response_payload.get("knowledge_structure_available")
                ):
                    if render_trail_rows(
                        [dict(
                            action="open_knowledge_structure",
                            title="Explore the Knowledge Structure",
                            description="Foundations, connections, and questions—mapped into one clear view.",
                            icon="schema",
                        )],
                        key=f"{response_card_key}_open_knowledge_structure",
                        heading="",
                        disabled=bool(st.session_state.get("_nc_pending_request")),
                    ):
                        ks_topic = str(
                            response_payload.get("knowledge_structure_topic") or ""
                        ).strip()
                        if ks_topic:
                            # The profile's Subject may be an LLM paraphrase. Use the
                            # original learning topic, which also matches the map saved
                            # alongside this initial answer.
                            ks_action = knowledge_structure_action(ks_topic)
                            _queue_new_chat_request(
                                ks_action.get("prompt") or ks_topic,
                                "interrogate",
                                request_kind=ks_action.get("request_kind") or "",
                                semantic_topic=ks_action.get("semantic_topic") or ks_topic,
                                knowledge_structure_data=response_payload.get(
                                    "knowledge_structure_data"
                                ),
                            )
                elif (
                    isinstance(response_payload, dict)
                    and response_payload.get("explain_ks_decision")
                ):
                    st.markdown(no_knowledge_structure_notice(guidance_seed))

                if payload_info.get("choice_rows"):
                    _render_saved_choices(payload_info, response_card_key)
                elif is_meaning_check:
                    meaning = render_clarification_choices(
                        response_prompt, response_card_key,
                        disabled=bool(st.session_state.get("_nc_generating") or st.session_state.get("_nc_pending_request")),
                    )
                    if meaning:
                        _queue_new_chat_request(meaning, "interrogate")

                next_step = render_learning_trail(
                    response_prompt, text, payload_info, response_card_key,
                    disabled=bool(st.session_state.get("_nc_generating") or st.session_state.get("_nc_pending_request")),
                )
                if next_step:
                    _queue_new_chat_request(
                        f"{next_step['title']} — {next_step['topic']}", "interrogate",
                        request_kind="learning_trail", offer_subject_choice=False,
                        learning_trail_action={
                            "action": next_step["action"], "topic": next_step["topic"],
                            "answer": text[:6000], "owner": st.session_state.visitor_id,
                            "chat": st.session_state.chat_active_id,
                        },
                    )

                st.markdown(
                    f"<div style='margin-top:14px; text-align:right; color:#64748b; font-size:11px;'>{ts or now_label()}</div>",
                    unsafe_allow_html=True,
                )

    def _render_question_map_response_icon() -> None:
        icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
        icon_data = base64.b64encode(icon_path.read_bytes()).decode("ascii")
        st.markdown(
            f'<div class="ini-qmap-avatar-anchor">'
            f'<img src="data:image/png;base64,{icon_data}" alt="InI">'
            f'</div>',
            unsafe_allow_html=True,
        )

    def _select_question_map_section(state_key: str, section: str) -> None:
        st.session_state[state_key] = section

    def _dismiss_direct_answer_notice(state_key: str) -> None:
        st.session_state[state_key] = True

    def _render_direct_answer_notice(
        matches: List[Any],
        *,
        section_state_key: str,
        notice_key: str,
        dismissed_state_key: str,
    ) -> None:
        if not matches or st.session_state.get(dismissed_state_key, False):
            return

        question_map_stages = [
            "Orientation",
            "Foundations",
            "Mechanisms",
            "Methods & Tools",
            "Applications",
            "Pitfalls",
            "Advanced / Future",
        ]
        control_token = abs(hash(notice_key))
        matches_by_stage: Dict[str, List[Any]] = {}
        for match in matches:
            matches_by_stage.setdefault(match.section, []).append(match)

        # Compound prompts can place their direct answers in different learning
        # stages. Point to every relevant capsule and expose the same numbering
        # used on the highlighted question cards, so answers 2 and 3 are never
        # hidden behind an unexplained stage change.
        for stage_index, section in enumerate(question_map_stages):
            stage_matches = matches_by_stage.get(section) or []
            if not stage_matches:
                continue

            part_numbers = sorted({match.part_index for match in stage_matches})
            total_parts = max(match.total_parts for match in stage_matches)
            if len(part_numbers) == 1:
                notice_label = f"Direct answer {part_numbers[0]} of {total_parts} ×"
            else:
                joined_parts = " & ".join(str(number) for number in part_numbers)
                notice_label = f"Direct answers {joined_parts} of {total_parts} ×"

            st.button(
                notice_label,
                key=f"direct_answer_pointer_stage_{stage_index}_{control_token}",
                width="content",
                help="Dismiss these direct-answer guides",
                on_click=_dismiss_direct_answer_notice,
                args=(dismissed_state_key,),
            )

    def _discussion_questions_for(topic: str, set_number: int = 1) -> List[str]:
        clean_topic = (topic or "this topic").strip()
        plural_topic = clean_topic.lower().endswith("s")
        work_verb = "do" if plural_topic else "does"
        utility_verb = "are" if plural_topic else "is"
        if set_number <= 1:
            return [
                f"Which direction within {clean_topic} should we explore first—core concepts, mechanisms, applications, or limitations?",
                f"How {work_verb} {clean_topic} work in practice, and which processes or methods matter most?",
                f"Where {utility_verb} {clean_topic} most useful, and what trade-offs should someone understand?",
            ]
        return [
            f"What evidence or examples best demonstrate the important ideas in {clean_topic}?",
            f"What common misconceptions or failure modes appear when people work with {clean_topic}?",
            f"What advanced or emerging direction in {clean_topic} would be most valuable to examine next?",
        ]

    def _render_discussion_answer_card(
        response_key: str,
        payload: Dict[str, Any],
    ) -> None:
        meta = payload.get("discussion_answer") or {}
        question = (meta.get("question") or payload.get("prompt") or "").strip()
        answer = (payload.get("text") or "").strip()
        index = int(meta.get("index", 0))
        total = int(meta.get("count", 3))
        expanded_key = f"discussion_expanded_{response_key}"
        expanded = bool(
            st.session_state.get(expanded_key, False)
            or meta.get("expanded_answer", False)
        )
        preview = answer if expanded or len(answer) <= 900 else answer[:900].rsplit(" ", 1)[0] + "…"

        response_icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
        response_icon_data = base64.b64encode(response_icon_path.read_bytes()).decode("ascii")
        with st.container(horizontal=True, vertical_alignment="top", gap="small"):
            st.markdown(
                f'<img class="ini-response-avatar" src="data:image/png;base64,{response_icon_data}" alt="InI">',
                unsafe_allow_html=True,
            )
            with st.container(border=False, key=f"discussion_answer_card_{response_key}"):
                st.markdown(
                    f'<div class="ini-discussion-question-inner"><b>{escape(question)}</b></div>',
                    unsafe_allow_html=True,
                )
                st.markdown(preview)
                if len(answer) > 900:
                    if st.button(
                        "Show less" if expanded else "More",
                        key=f"discussion_more_{response_key}",
                        width="content",
                    ):
                        st.session_state[expanded_key] = not expanded
                        st.rerun()

                with st.container(horizontal=True, gap="small"):
                    if st.button("Explain More", key=f"discussion_explain_{response_key}", width="content"):
                        _queue_new_chat_request("Explain more", "interrogate")
                    if index > 0 and st.button(
                        "Previous Question",
                        key=f"discussion_previous_{response_key}",
                        width="content",
                    ):
                        _queue_new_chat_request("Previous Question", "interrogate")
                    if index < total - 1:
                        if st.button(
                            "Next Question",
                            key=f"discussion_next_{response_key}",
                            width="content",
                        ):
                            _queue_new_chat_request("Next Question", "interrogate")
                    elif st.button(
                        "Next Question Set",
                        key=f"discussion_next_set_{response_key}",
                        width="content",
                    ):
                        _queue_new_chat_request("Next Question Set", "interrogate")

                st.markdown(
                    f"<div style='margin-top:14px; text-align:right; color:#64748b; font-size:11px;'>{payload.get('ts') or now_label()}</div>",
                    unsafe_allow_html=True,
                )

    def _render_active_discussion_panel() -> None:
        state = st.session_state.get("chat_active_discussion")
        if not isinstance(state, dict) or not state.get("questions"):
            return
        questions = list(state.get("questions") or [])[:3]
        st.markdown('<div class="ini-discussion-panel"><b>Continue Discussion</b></div>', unsafe_allow_html=True)
        for index, question in enumerate(questions):
            if st.button(
                f"{index + 1}. {question}",
                key=f"discussion_question_{state.get('set_number', 1)}_{index}",
                width="content",
            ):
                _queue_new_chat_request(str(index + 1), "interrogate")
        awaiting = state.get("awaiting_option_index")
        if isinstance(awaiting, int) and 0 <= awaiting < len(questions):
            st.caption(
                "Type the option you want in the input bar below—for example: core concepts, mechanisms, applications, or limitations."
            )

    def _render_branch_simple_response(
        branch_idx: int,
        text: str,
        ts: str,
        followups: Optional[List[str]] = None,
        clarification_ctas: bool = False,
        stream_response: bool = False,
        topic_profile: Optional[List[tuple[str, str]]] = None,
        compact_profile: bool = False,
        clarification_title: str = "",
        response_payload: Optional[Dict[str, Any]] = None,
        stream_follow: bool = False,
    ) -> None:
        if isinstance(response_payload, dict) and response_payload.get("discussion_answer"):
            discussion_prompt = str(
                response_payload.get("profile_prompt")
                or (response_payload.get("discussion_answer") or {}).get("topic")
                or response_payload.get("prompt")
                or ""
            ).strip()
            discussion_profile = _profile_for_response(
                discussion_prompt,
                response_payload,
            )
            answer_col, profile_col = st.columns(
                [1.55, 1],
                gap="medium",
                vertical_alignment="top",
            )
            with answer_col:
                _render_discussion_answer_card(
                    f"branch_{branch_idx}",
                    response_payload,
                )
            with profile_col:
                render_topic_profile(discussion_profile, compact=True)
            return
        _render_simple_response(
            f"branch_response_card_{branch_idx}",
            text,
            ts,
            followups,
            clarification_ctas,
            stream_response,
            topic_profile,
            compact_profile,
            clarification_title,
            response_payload,
            stream_follow,
        )

    def _render_branch_question_map(branch_idx: int, branch: Dict[str, Any]) -> None:

        
        data = branch.get("interrogate") or {}
        if not isinstance(data, dict) or not data.get("categories"):
            return

        _render_question_map_response_icon()
        with st.container(border=True, key=f"branch_response_card_{branch_idx}"):
            branch_ts = branch.get("ts") or now_label()
            continue_journey: dict[str, Any] = {}
            cats = data.get("categories") or {}
            branch_map_topic = str(
                # A confirmation CTA is stored as the branch prompt, while
                # the resolved learning subject is stored as the topic. The
                # map must follow that resolved subject instead of displaying
                # action text such as "Generate Question Map".
                branch.get("topic") or branch.get("prompt") or ""
            )

            intro = normalize_response_accuracy(
                (branch.get("intro") or "").strip(),
                branch_map_topic,
            )
            if intro:
                learning_paths, intro_without_paths = extract_learning_paths(intro)
                your_question, intro_without_question = extract_your_question(
                    intro_without_paths
                )
                core_explanation, intro_without_core = extract_core_explanation(
                    intro_without_question
                )
                learning_loop, intro_without_loop = extract_learning_loop(
                    intro_without_core
                )
                continue_journey, intro_without_journey = extract_continue_journey(
                    intro_without_loop
                )
                clean_intro, intro_followups = split_answer_and_embedded_followups(
                    intro_without_journey
                )
                profile_rows, intro_body = extract_topic_profile(
                    clean_intro or intro,
                    branch_map_topic,
                )
                profile_rows, prerequisites = split_prerequisites(profile_rows)

                render_topic_profile(profile_rows)
                render_nc_prerequisites(prerequisites)
                if intro_body:
                    render_nc_overview_pair(
                        branch_map_topic,
                        cats,
                        intro_body,
                        core_explanation,
                    )
                else:
                    render_nc_knowledge_map(
                        branch_map_topic,
                        cats,
                    )
                render_nc_your_question(
                    data.get("source_query") or branch_map_topic, profile_rows, cats,
                )
                render_nc_core_explanation(core_explanation)
                render_nc_learning_loop(learning_loop)

                if learning_paths:
                    render_nc_learning_paths(learning_paths)
                elif intro_followups:
                    render_nc_followup_panel(
                        intro_followups,
                        st.session_state.chat_active_id,
                    )

            branch_answers = branch.setdefault("answers", {})
            branch_followups = branch.setdefault("followups", {})
            branch_open_questions = set(branch.get("open_questions") or [])
            branch_visited_questions = set(branch.get("visited_questions") or [])

            ladder = [
                ("Orientation", ["Orientation"]),
                ("Foundations", ["Foundations"]),
                ("Mechanisms", ["Mechanisms"]),
                ("Methods & Tools", ["Methods & Tools"]),
                ("Applications", ["Applications"]),
                ("Pitfalls", ["Pitfalls"]),
                ("Advanced / Future", ["Advanced / Future"]),
            ]
            direct_answer_matches = find_direct_answer_matches(
                str(branch.get("topic") or branch.get("prompt") or ""),
                cats,
            )
            section_state_key = f"branch_{branch_idx}_qm_section"
            matcher_state_key = f"{section_state_key}_matcher_version"
            if direct_answer_matches and (
                section_state_key not in st.session_state
                or st.session_state.get(matcher_state_key) != FOCUS_MATCHER_VERSION
            ):
                st.session_state[section_state_key] = direct_answer_matches[0].section
                st.session_state[matcher_state_key] = FOCUS_MATCHER_VERSION

            question_map_panel = st.container(
                border=True,
                key=f"branch_question_map_panel_{branch_idx}",
            )
            with question_map_panel:
                with st.container(
                    horizontal=True,
                    horizontal_alignment="distribute",
                    vertical_alignment="center",
                    gap="small",
                    key=f"branch_qmap_header_{branch_idx}",
                ):
                    render_nc_section_title(
                        "Question Map",
                        card_class="ini-nc-qmap-marker",
                    )
                    hide_answers = st.toggle(
                        "Hide answers",
                        value=False,
                        key=f"branch_hide_answers_{branch_idx}",
                    )

                branch_notice_key = (
                    f"direct_answer_notice_branch_{branch_idx}_{abs(hash(str(branch.get('topic') or branch.get('prompt') or '')))}"
                )
                question_map_content = question_map_panel
                selected_section = st.radio(
                    "Question Map section",
                    [section for section, _ in ladder],
                    horizontal=True,
                    label_visibility="collapsed",
                    key=section_state_key,
                )
                _render_direct_answer_notice(
                    direct_answer_matches,
                    section_state_key=section_state_key,
                    notice_key=branch_notice_key,
                    dismissed_state_key=f"{branch_notice_key}_dismissed",
                )

            for section, cat_keys in ladder:
                qs = []
                for ck in cat_keys:
                    items = cats.get(ck) or []
                    for it in items:
                        q = (it.get("question") or "").strip()
                        if q and q not in qs:
                            qs.append(q)

                if not qs:
                    continue

                open_section = section == selected_section
                if open_section:
                    for q in qs:
                        visited = q in branch_visited_questions
                        is_open = q in branch_open_questions
                        button_label = f"✓ {q}" if visited else q

                        direct_answer_match = next(
                            (
                                match
                                for match in direct_answer_matches
                                if q == match.question
                            ),
                            None,
                        )
                        if direct_answer_match:
                            with question_map_content:
                                with st.container(
                                    key=f"direct_answer_qmap_branch_{branch_idx}_{section}_{abs(hash(q))}",
                                ):
                                    st.markdown(
                                        '<div class="ini-qmap-direct-answer-label">'
                                        f'Direct answer {direct_answer_match.part_index} of '
                                        f'{direct_answer_match.total_parts}</div>',
                                        unsafe_allow_html=True,
                                    )
                                    question_clicked = st.button(
                                        button_label,
                                        key=f"branch_{branch_idx}_q_{section}_{q}",
                                        type="secondary",
                                    )
                        else:
                            question_clicked = question_map_content.button(
                                button_label,
                                key=f"branch_{branch_idx}_q_{section}_{q}",
                                type="secondary",
                            )

                        if question_clicked:
                            branch_visited_questions.add(q)

                            if is_open:
                                branch_open_questions.discard(q)
                                branch["open_questions"] = sorted(list(branch_open_questions))
                                branch["visited_questions"] = sorted(list(branch_visited_questions))
                                st.session_state.chat_branch_answers[branch_idx] = branch
                                _persist_new_chat_session()
                                st.rerun()

                            if q in branch_answers:
                                branch_open_questions.add(q)
                                branch["open_questions"] = sorted(list(branch_open_questions))
                                branch["visited_questions"] = sorted(list(branch_visited_questions))
                                st.session_state.chat_branch_answers[branch_idx] = branch
                                _persist_new_chat_session()
                                st.rerun()

                            try:
                                with question_map_content:
                                    with st.spinner("Generating details... please wait."):
                                        resp = fetch_study(q, mode="focused")
                                        answer = normalize_whitespace_for_readability(
                                            normalize_mojibake(resp.get("answer", "") or "")
                                        ).strip() or "No answer generated."

                                        branch_answers[q] = {
                                            "text": answer,
                                            "incomplete": bool(resp.get("incomplete")),
                                            "stop_reason": resp.get("stop_reason") or None,
                                            "prompt": q,
                                            "mode": "deep",
                                        }
                                        branch_followups[q] = resp.get("followups") or []
                                        branch_open_questions.add(q)
                                        branch["answers"] = branch_answers
                                        branch["followups"] = branch_followups
                                        branch["open_questions"] = sorted(list(branch_open_questions))
                                        branch["visited_questions"] = sorted(list(branch_visited_questions))
                                        st.session_state.chat_branch_answers[branch_idx] = branch
                                        _persist_new_chat_session()

                                st.rerun()

                            except Exception as e:
                                question_map_content.error(f"Error calling /study/ai: {e}")

                        if q in branch_open_questions and not hide_answers:
                            answer_obj = branch_answers.get(q, {})
                            raw_answer = (
                                (answer_obj.get("text") or "").strip()
                                if isinstance(answer_obj, dict)
                                else str(answer_obj or "").strip()
                            )

                            if raw_answer:
                                clean_answer, embedded_followups = split_answer_and_embedded_followups(raw_answer)

                                followups = embedded_followups or branch_followups.get(q, [])
                                with question_map_content:
                                    _render_nc_ai_bubble(
                                        "##### Answer\n\n" + (clean_answer or raw_answer),
                                        "",
                                        answer_card_key=f"qmap_answer_card_{abs(hash(f'branch:{branch_idx}:{q}'))}",
                                    )
                                    if followups:
                                        render_nc_section_title("Suggested Follow-ups")
                                        render_followup_links(
                                            "chat",
                                            followups,
                                            st.session_state.chat_active_id,
                                            target="_blank",
                                        )

                                is_incomplete = False
                                if isinstance(answer_obj, dict):
                                    is_incomplete = bool(answer_obj.get("incomplete"))

                                if is_incomplete:
                                    branch_continue_key = f"branch::{branch_idx}::{q}"
                                    st.caption("This response is unfinished. Your received text has been kept.")

                                    if st.button("Continue response", key=f"branch_{branch_idx}_cont_{section}_{q}"):
                                        st.session_state._nc_continue_loading_q = branch_continue_key
                                        st.rerun()

                                    if st.session_state._nc_continue_loading_q == branch_continue_key:
                                        st.markdown("⏳ **Continuing...**")

                                        previous_text = (answer_obj.get("text") or "").strip()
                                        mode = (answer_obj.get("mode") or "deep").strip()

                                        if previous_text:
                                            try:
                                                resp = fetch_study(
                                                    topic=q,
                                                    mode=mode,
                                                    continue_mode=True,
                                                    previous_answer=previous_text,
                                                )

                                                chunk = normalize_whitespace_for_readability(
                                                    normalize_mojibake(resp.get("answer", "") or "")
                                                ).strip()

                                                branch_answers[q] = recover_answer(answer_obj, {**resp, "answer": chunk})

                                                if resp.get("followups"):
                                                    branch_followups[q] = resp.get("followups") or []

                                                branch["answers"] = branch_answers
                                                branch["followups"] = branch_followups
                                                st.session_state.chat_branch_answers[branch_idx] = branch
                                                _persist_new_chat_session()

                                            except Exception:
                                                st.error("Could not continue right now. Your answer is unchanged; please try again.")

                                            finally:
                                                st.session_state._nc_continue_loading_q = None

                                            st.rerun()

                                question_map_panel.markdown("---")

            render_nc_continue_journey(continue_journey)
            st.markdown(
                f"<div style='margin-top:14px; text-align:right; color:#64748b; font-size:11px;'>{branch_ts}</div>",
                unsafe_allow_html=True,
            )

    def _render_nc_user_bubble(
        text: str,
        ts: str = "",
        extra_class: str = "",
        query_mode: str = "",
    ) -> None:
        prompt = (text or "").strip()
        if not prompt:
            return

        class_names = "nc-user-bubble"
        if extra_class:
            class_names += f" {extra_class.strip()}"

        ts_html = ""
        if ts:
            ts_html = f"<div style='margin-top:6px; text-align:right; color:#64748b; font-size:11px;'>{ts}</div>"

        mode_html = ""
        if (query_mode or "").strip().lower() == "illustrate":
            mode_html = (
                '<div class="nc-user-bubble__mode" aria-label="Illustrate query" '
                'style="display:flex;align-items:center;justify-content:flex-start;align-self:flex-start;gap:6px;'
                'margin-top:7px;padding-left:3px;color:#111827;font-size:11px;'
                'font-weight:650;letter-spacing:.01em;">'
                '<span aria-hidden="true" style="width:6px;height:6px;border-radius:50%;'
                'background:#f51b3f;box-shadow:0 0 0 3px rgba(245,27,63,.10);"></span>'
                '<span>Illustrate</span></div>'
            )

        bubble_html = (
            f'<div class="{class_names}" '
            'style="display:flex;justify-content:flex-end;margin:10px 0 14px 0;">'
            '<div style="display:flex;flex-direction:column;align-items:flex-end;max-width:68%;">'
            '<div class="nc-user-bubble__content" '
            'style="max-width:100%;box-sizing:border-box;background:#f3f4f6;color:#111827;'
            'border:1px solid #e5e7eb;border-radius:18px;padding:10px 14px;'
            'line-height:1.45;font-size:14px;box-shadow:0 1px 2px rgba(15,23,42,0.04);">'
            f'<span class="nc-user-bubble__prompt">{prompt}</span>{ts_html}</div>'
            f'{mode_html}</div></div>'
        )
        st.markdown(bubble_html, unsafe_allow_html=True)





    def _render_nc_ai_bubble(
        text: str,
        ts: str = "",
        answer_card_key: str = "",
    ) -> None:
        body = (text or "").strip()
        if not body:
            return

        body = re.sub(r"<[^>]+>", "", body)
        # =========================
        # Highlight Engine
        # =========================

        def apply_highlights(s: str) -> str:

            # == highlighted text ==
            s = re.sub(
                r"==(.+?)==",
                r'<span style="background:#fef08a; padding:2px 5px; border-radius:6px; font-weight:600;">\1</span>',
                s,
                flags=re.DOTALL
            )

            # **important**
            s = re.sub(
                r"\*\*(.+?)\*\*",
                r'<span style="color:#111827; font-weight:800;">\1</span>',
                s,
                flags=re.DOTALL
            )

            # `inline code`
            s = re.sub(
                r"`(.+?)`",
                r'<span style="background:#f3f4f6; padding:2px 6px; border-radius:6px; font-family:monospace;">\1</span>',
                s,
                flags=re.DOTALL
            )

            return s

        body = apply_highlights(body)

        answer_container = (
            st.container(border=True, key=answer_card_key)
            if answer_card_key
            else st.container(border=True)
        )
        with answer_container:
            st.markdown(body, unsafe_allow_html=True)

            if ts:
                st.markdown(
                    f"""
                    <div style="
                        margin-top:10px;
                        text-align:right;
                        color:#64748b;
                        font-size:11px;
                    ">
                        {ts}
                    </div>
                    """,
                    unsafe_allow_html=True,
                )






    


    




    def _looks_like_live_local_query(text: str) -> bool:
        s = (text or "").strip().lower()
        phrases = {
            "water rate", "electricity rate", "near me",
        }
        words = set(re.findall(r"[a-z0-9]+", s))
        markers = {
            "today", "current", "latest", "now", "gas", "petrol", "diesel",
            "price", "weather", "temperature", "maryland",
            "dc", "usa", "local",
        }
        return bool(words & markers) or any(phrase in s for phrase in phrases)

    def _looks_like_ini_version_query(text: str) -> bool:
        s = re.sub(r"[^a-z0-9. ]+", " ", (text or "").lower()).strip()
        return bool(
            re.search(r"\bv0\.1\.[1-5]\b", s)
            or re.search(r"\b(your|ini|yourself)\b.*\b(version|update|release|improved)\b", s)
            or re.search(r"\b(version|update|release)\b.*\b(your|ini|yourself)\b", s)
        )

    def _is_ambiguous_context_followup(text: str) -> bool:
        s = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()
        continuation = re.sub(
            r"^(?:so|and|okay|ok|well|then)\s+",
            "",
            s,
        ).strip()
        return bool(
            continuation in {
                "what else", "anything else", "tell me more", "what more",
                "go on", "continue",
            }
            or re.match(r"^(more|what|how) (about|on) (it|this|that|the topic)$", s)
            or re.search(
                r"\b(?:give|get|show|tell)\s+(?:me\s+)?(?:the\s+)?"
                r"(?:details|full details|complete answer|complete explanation)\b",
                s,
            )
            or re.search(
                r"\b(?:expand|elaborate)(?:\s+(?:on|upon))?\s+"
                r"(?:it|this|that|the answer|your answer)\b",
                s,
            )
        )

    def _is_initial_answer_format_request(text: str) -> bool:
        """Recognize IA as InI's response format, not a new learning subject."""
        s = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()
        return bool(
            re.fullmatch(
                r"(?:please )?(?:give|show|answer|present|write|format|put)?\s*"
                r"(?:it|this|that|the answer)?\s*(?:in|as|using)?\s*"
                r"(?:the )?(?:form|format)?\s*(?:of )?(?:an )?"
                r"(?:initial answer|ia)",
                s,
            )
            or re.search(
                r"\b(?:in the form of|in|as|using)\s+(?:an\s+)?"
                r"(?:initial answer|ia)\b",
                s,
            )
        )

    def _latest_meaningful_chat_topic() -> str:
        """Recover the active subject while ignoring ambiguous follow-up branches."""
        for item in reversed(st.session_state.chat_branch_answers or []):
            if not isinstance(item, dict):
                continue
            if item.get("kind") == "direct":
                direct_payload = item.get("direct_answer") or {}
                if (
                    isinstance(direct_payload, dict)
                    and direct_payload.get("intent") in {
                        "context_topic_correction",
                        "context_topic_correction_accepted",
                    }
                ):
                    continue
            interrogate_payload = item.get("interrogate") or {}
            if (
                item.get("kind") == "interrogate"
                and isinstance(interrogate_payload, dict)
                and interrogate_payload.get("intent") == "clarify"
            ):
                # Older builds could persist a full Question Map even though
                # the intent layer had classified the message as clarification.
                continue
            candidate = str(item.get("topic") or "").strip()
            if candidate and not _is_ambiguous_context_followup(candidate):
                return re.sub(
                    r"^(?:please\s+)?(?:generate|create|build|make)\s+(?:me\s+)?(?:a\s+)?(?:question map|qmap)\s+(?:for|on|about)\s+",
                    "",
                    candidate,
                    flags=re.IGNORECASE,
                ).strip() or candidate

        for candidate in (
            st.session_state.get("chat_root_topic"),
            (st.session_state.get("chat") or {}).get("topic"),
        ):
            candidate = str(candidate or "").strip()
            if candidate and not _is_ambiguous_context_followup(candidate):
                return candidate
        return ""

    def _latest_structured_chat_topic() -> str:
        """Return the subject that supplied the active structured context."""
        for item in reversed(st.session_state.chat_branch_answers or []):
            if not isinstance(item, dict) or item.get("kind") != "interrogate":
                continue
            candidate = str(item.get("topic") or "").strip()
            if candidate:
                return candidate
        return str(st.session_state.get("chat_root_topic") or "").strip()

    def _active_topic_context_candidates() -> List[str]:
        """Collect short subject names from the latest structured response."""
        candidates: List[str] = []
        structured_items = [
            item
            for item in reversed(st.session_state.chat_branch_answers or [])
            if isinstance(item, dict) and item.get("kind") == "interrogate"
        ]
        if not structured_items and st.session_state.chat_root_intro:
            structured_items = [
                {
                    "topic": st.session_state.chat_root_topic,
                    "intro": st.session_state.chat_root_intro,
                }
            ]

        for item in structured_items[:1]:
            topic = str(item.get("topic") or "").strip()
            if topic:
                candidates.append(topic)

            intro = str(item.get("intro") or "").strip()
            if not intro:
                continue
            profile_rows, _ = extract_topic_profile(intro)
            for label, value in profile_rows:
                normalized_label = re.sub(r"[^a-z]+", " ", label.lower()).strip()
                if normalized_label not in {"subject", "related topics"}:
                    continue
                candidates.extend(
                    part.strip()
                    for part in re.split(r"[;,|]", value or "")
                    if part.strip()
                )

        deduplicated: List[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
            if key and key not in seen:
                seen.add(key)
                deduplicated.append(candidate)
        return deduplicated

    def _latest_assistant_conversation_reply() -> str:
        """Return the latest conversational answer for short-reply resolution."""
        for item in reversed(st.session_state.chat_branch_answers or []):
            if not isinstance(item, dict):
                continue
            if item.get("kind") != "direct":
                return ""
            payload = item.get("direct_answer") or {}
            if not isinstance(payload, dict):
                return ""
            if str(payload.get("response_mode") or "").lower() == "conversation":
                text = str(payload.get("text") or "").strip()
                if text:
                    return text
            # Do not search past the latest turn for an old conversation or
            # unresolved clarification after another response has replaced it.
            return ""

        payload = st.session_state.get("chat_direct_answer")
        if isinstance(payload, dict) and str(payload.get("response_mode") or "").lower() == "conversation":
            return str(payload.get("text") or "").strip()
        return ""

    def _looks_like_answer_to_last_question(text: str, previous_reply: str) -> bool:
        """Resolve natural fragments against InI's immediately preceding question."""
        s = re.sub(r"[^a-z0-9+#. -]+", " ", (text or "").lower()).strip()
        words = re.findall(r"[a-z0-9+#.-]+", s)
        if not previous_reply or "?" not in previous_reply or not (0 < len(words) <= 14):
            return False
        if _is_explicit_qm_prompt(text) or re.match(
            r"^(new topic|teach me|explain|define|compare|generate|create|build|make)\b", s
        ):
            return False

        contextual_starts = (
            "yes", "no", "yeah", "nope", "maybe", "probably", "not really",
            "quite", "very", "really", "pretty", "slightly", "a little",
            "too ", "at ", "in ", "on ", "because ", "mostly ", "just ",
        )
        feeling_words = {
            "comfortable", "uncomfortable", "fine", "good", "bad", "better",
            "worse", "hot", "cold", "tired", "busy", "okay", "ok",
        }
        return s.startswith(contextual_starts) or bool(set(words) & feeling_words) or len(words) == 1

    def _dedupe_followups(items: list[str]) -> list[str]:
        out: list[str] = []
        seen = set()
        for x in items or []:
            item = (x or "").strip()
            key = item.lower()
            if item and key not in seen:
                seen.add(key)
                out.append(item)
        return out

    def _collect_active_nc_followups() -> list[str]:
        candidates: list[str] = []

        direct_payload = st.session_state.chat_direct_answer
        if isinstance(direct_payload, dict):
            candidates.extend(direct_payload.get("followups") or [])

        intro_text = (st.session_state.chat_intro or "").strip()
        if intro_text:
            _, intro_followups = split_answer_and_embedded_followups(intro_text)
            candidates.extend(intro_followups)

        for vals in (st.session_state.chat_followups or {}).values():
            if isinstance(vals, list):
                candidates.extend(vals)

        for item in st.session_state.chat_branch_answers or []:
            if not isinstance(item, dict):
                continue

            kind = (item.get("kind") or "").strip().lower()

            if kind == "direct":
                direct_payload = item.get("direct_answer") or {}
                if isinstance(direct_payload, dict):
                    candidates.extend(direct_payload.get("followups") or [])

            elif kind == "interrogate":
                intro = (item.get("intro") or "").strip()
                if intro:
                    _, intro_followups = split_answer_and_embedded_followups(intro)
                    candidates.extend(intro_followups)

                for vals in (item.get("followups") or {}).values():
                    if isinstance(vals, list):
                        candidates.extend(vals)

        return _dedupe_followups(candidates)

    def _resolve_typed_followup(prompt_text: str) -> str:
        raw = (prompt_text or "").strip()
        if not raw:
            return raw

        candidates = _collect_active_nc_followups()
        if not candidates:
            return raw

        # Numeric selection: "2" or "2."
        m = re.match(r"^\s*(\d+)\.?\s*$", raw)
        if m:
            idx = int(m.group(1))
            if 1 <= idx <= len(candidates):
                return candidates[idx - 1]

        raw_norm = re.sub(r"\s+", " ", raw.lower()).strip()

        # A typed learning topic can legitimately occur inside an older IA
        # question (for example, "Machine Learning"). Expanding by substring
        # silently replaces that new topic with stale conversation text.
        # Keep only explicit, exact question selection here; abbreviated
        # selection remains available through the numbered choices above.
        for cand in candidates:
            cand_norm = re.sub(r"\s+", " ", cand.lower()).strip()
            if raw_norm == cand_norm:
                return cand

        return raw

    def _refresh_chat_user_profile(current_text: str = "") -> Dict[str, Any]:
        """Remember a self-declared identity as chat context, never as authentication."""
        profile = dict(st.session_state.get("chat_user_profile") or {})
        history = [
            str(item.get("text") or "")
            for item in (st.session_state.get("chat_query_log") or [])
            if isinstance(item, dict)
        ]
        history.append(current_text or "")
        normalized_turns = [
            re.sub(r"[^a-z0-9 ]+", " ", value.lower()).strip()
            for value in history
        ]

        previous_name = str(profile.get("preferred_name") or "").strip()
        if (profile.get("identity_source") == "self_reported" and previous_name
                and parse_self_introduction("I am " + previous_name).get("kind") == "role"):
            profile.pop("preferred_name", None)
        introduction = parse_self_introduction(current_text)
        if introduction.get("kind") == "name":
            profile["preferred_name"] = introduction["value"]
            profile["identity_source"] = "self_reported"
        elif introduction.get("kind") == "role":
            profile["self_reported_role"] = introduction["value"]

        creator_declared = any(
            re.search(r"\bi am\s+sid\b.*\b(?:your\s+)?creator\b", value)
            for value in normalized_turns
        )
        sudipto_declared = any(value == "sudipto" for value in normalized_turns)
        if creator_declared:
            profile.update(
                {
                    "full_name": "Sudipto",
                    "preferred_name": "Sid",
                    "relationship": "creator",
                    "identity_source": "self_reported",
                }
            )
        elif sudipto_declared and profile.get("preferred_name") == "Sid":
            profile["full_name"] = "Sudipto"

        st.session_state.chat_user_profile = profile
        return profile

    def _chat_identity_answer(
        text: str,
        profile: Dict[str, Any],
    ) -> Optional[str]:
        normalized = re.sub(
            r"[^a-z0-9 ']+", " ", (text or "").lower().replace("’", "'")
        ).strip()
        full_name = str(profile.get("full_name") or "").strip()
        preferred_name = str(profile.get("preferred_name") or "").strip()
        asks_name = bool(re.search(
            r"\b(?:do you (?:know|remember)|what(?:'s|s| is)|tell me)\s+my\s+(?:full\s+)?name\b",
            normalized,
        ))
        if asks_name and (full_name or preferred_name):
            preferred_detail = (
                f", and you prefer to be called {preferred_name}"
                if full_name and preferred_name and full_name != preferred_name else ""
            )
            return (
                f"You identified yourself to me as {full_name or preferred_name}{preferred_detail}. "
                "I remember that within this conversation."
            )
        if asks_name and str(profile.get("self_reported_role") or "").casefold() in {
            "your founder", "your creator",
        }:
            return (
                "Based on what you’ve told me—that you’re InI’s founder or creator—"
                "you’re Sudipto, who prefers to be called Sid. "
                "That’s a conversational inference, not a verified account identity."
            )
        if preferred_name and re.search(r"\bi am\s+sid\b.*\bcreator\b", normalized):
            return (
                f"Yes, {preferred_name}. I remember that you identified yourself as my creator, "
                f"{full_name or preferred_name}."
            )
        return None

    def _is_topic_recommendation_request(text: str) -> bool:
        normalized = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()
        return bool(
            re.search(
                r"^(?:please\s+)?(?:can you\s+|could you\s+|would you\s+)?"
                r"(?:suggest|recommend)(?:\s+me)?\s+(?:a|one|some)\s+"
                r"(?:topic|subject)(?:\s+to\s+(?:learn|study|explore))?$",
                normalized,
            )
        )

    def _topic_recommendation_copy(topic: str) -> str:
        normalized_topic = (topic or "").strip().casefold()
        if normalized_topic == "kubernetes":
            return (
                "Try **Kubernetes**. It is a practical topic that connects containers, deployment, "
                "scaling, and modern cloud infrastructure, and it is within one of my stronger "
                "learning areas. If it interests you, ask me to generate a Question Map for "
                "Kubernetes."
            )
        if normalized_topic == "spatial artificial intelligence":
            return (
                "Try **spatial artificial intelligence**. It connects perception, mapping, computer "
                "vision, robotics, and reasoning about physical environments. If it interests you, "
                "ask me to generate a Question Map for spatial artificial intelligence."
            )
        if normalized_topic == "quantum computing":
            return (
                "Try **quantum computing**. It offers a structured path through qubits, superposition, "
                "entanglement, algorithms, and hardware limitations. If it interests you, ask me to "
                "generate a Question Map for quantum computing."
            )
        return (
            "Try **gradient descent**. It is a focused starting point that connects calculus, "
            "machine learning, and practical model training, and it is within one of my stronger "
            "learning areas. If it interests you, ask me to generate a Question Map for gradient "
            "descent."
        )

    def _next_topic_recommendation(current_topic: str) -> str:
        sequence = [
            "gradient descent",
            "Kubernetes",
            "spatial artificial intelligence",
            "quantum computing",
        ]
        normalized_current = (current_topic or "").strip().casefold()
        for index, candidate in enumerate(sequence):
            if candidate.casefold() == normalized_current:
                return sequence[(index + 1) % len(sequence)]
        return sequence[0]

    def _is_positive_acknowledgement(text: str) -> bool:
        normalized = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()
        if normalized in {
            "cool", "nice", "awesome", "wonderful", "perfect", "great",
            "all good", "sounds good", "that works",
        }:
            return True
        return bool(
            re.fullmatch(
                r"(?:it is|its|that is|thats|this is)\s+"
                r"(?:(?:so|very|really|quite|pretty|extremely)\s+)?"
                r"(?:awesome|amazing|great|excellent|fantastic|nice|wonderful|"
                r"brilliant|perfect|helpful|beautiful)",
                normalized,
            )
        )

    def _local_conversation_answer(
        text: str,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Handle elementary dialogue acts before any remote backend routing."""
        normalized = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()
        active_profile = profile or {}
        preferred_name = str(active_profile.get("preferred_name") or "").strip()
        address = f", {preferred_name}" if preferred_name else ""

        introduction = parse_self_introduction(text)
        if introduction.get("kind") == "role":
            return role_acknowledgement(introduction["value"])
        if introduction.get("kind") == "name":
            return f"Nice to meet you, {introduction['value']}. I’ll remember that in this conversation."

        if _is_positive_acknowledgement(normalized):
            return f"Glad to hear it{address}."

        casual_normalized = re.sub(
            r"\s+(?:ini|cd|cg|man|buddy|bro|friend|mate)$", "", normalized
        ).strip()
        if casual_normalized in {
            "whats going on", "what is going on", "so whats going on",
            "so what is going on", "whats up", "what is up", "so whats up",
        }:
            return f"I’m here with you{address}. What’s going on?"

        if _is_topic_recommendation_request(normalized):
            return _topic_recommendation_copy("gradient descent")

        if re.search(
            r"\b(what|which).*(topics?|subjects?|areas?).*(do you know|can you cover|can you help|support)\b",
            normalized,
        ) or re.search(
            r"\b(what all|which).*(do you know|can you cover).*(topics?|subjects?|areas?)\b",
            normalized,
        ):
            return (
                "I am strongest today at structured learning around artificial intelligence, "
                "machine learning, data science, computer science, software and cloud concepts "
                "such as Kubernetes, quantum computing, and cognitive science. I can discuss "
                "other educational topics too, but the depth and reliability may vary. I am still "
                "in active development, so I can occasionally misunderstand a request or produce "
                "an uneven result. I do not claim verified specialist support for medical, legal, "
                "or financial advice. Give me a topic and I will tell you honestly whether I can "
                "explain it or build a reliable Question Map."
            )

        if normalized in {
            "rest for today", "lets rest for today", "let us rest for today",
            "done for today", "thats all for today", "that is all for today",
            "we are done for today", "call it a day",
        }:
            return f"Of course{address}. Rest well—we can pick this up next time."

        return None

    def _run_new_chat_interrogate(
        topic_text: str,
        show_spinner: bool = True,
        forced_knowledge_structure_topic: str = "",
        forced_knowledge_structure_data: Optional[Dict[str, Any]] = None,
        learning_trail_action: Optional[Dict[str, Any]] = None,
    ) -> None:
        # Context-dependent phrases must remain verbatim. Otherwise the fuzzy
        # follow-up resolver can expand "what else" into an older suggested
        # question merely because that question contains the same words.
        if (
            not _is_ambiguous_context_followup(topic_text)
            and not abbreviation_clarification(topic_text)
            and not isinstance(st.session_state.get("chat_active_discussion"), dict)
        ):
            topic_text = _resolve_typed_followup(topic_text)
        display_topic_text = topic_text.strip()
        forced_ks_topic = re.sub(
            r"\s+", " ", (forced_knowledge_structure_topic or "").strip()
        ).strip(" .?!:;-")
        interpreted_turn = interpret_turn(display_topic_text)
        semantic_topic_text = (
            interpreted_turn.semantic_text
            if interpreted_turn.has_substantive_text
            else display_topic_text
        )
        initial_answer_format_requested = _is_initial_answer_format_request(
            display_topic_text
        )
        if initial_answer_format_requested:
            active_ia_topic = _latest_meaningful_chat_topic()
            if active_ia_topic:
                semantic_topic_text = (
                    extract_learning_topic(active_ia_topic) or active_ia_topic
                ).strip()
                topic_text = semantic_topic_text
        explicit_ks_topic = extract_knowledge_structure_topic(display_topic_text)
        if forced_ks_topic or explicit_ks_topic:
            semantic_topic_text = forced_ks_topic or explicit_ks_topic
        active_learning_topic = _latest_structured_chat_topic()
        semantic_topic_text = resolve_learning_followup(
            semantic_topic_text,
            active_learning_topic,
        )
        resolved_term = "" if forced_ks_topic or learning_trail_action else resolve_term(
            display_topic_text, _latest_meaningful_chat_topic()
        )
        semantic_topic_text = resolved_term or semantic_topic_text
        semantic_intent = detect_intent(semantic_topic_text)
        self_contained_request = is_self_contained_request(
            display_topic_text, semantic_intent,
        )
        substantive_learning_turn = bool(
            semantic_intent.get("should_interrogate", False)
            or (
                semantic_intent.get("should_answer_direct", False)
                and self_contained_request
            )
        )
        active_capability_boundary = st.session_state.get(
            "chat_active_capability_boundary"
        )
        normalized_boundary_reply = re.sub(
            r"[^a-z0-9 ]+",
            " ",
            display_topic_text.lower(),
        ).strip()
        boundary_followup = bool(
            re.match(
                r"^(?:yes|yeah|yep|sure|okay|ok|please|go ahead|do it|"
                r"continue|explain|explain more|tell me more)\b",
                normalized_boundary_reply,
            )
        )
        if isinstance(active_capability_boundary, dict) and boundary_followup:
            blocked_topic = str(
                active_capability_boundary.get("source_topic") or ""
            ).strip()
            if blocked_topic:
                topic_text = blocked_topic
                semantic_topic_text = blocked_topic
        elif assess_capability(display_topic_text) is None:
            st.session_state.chat_active_capability_boundary = None
        context_correction_question = ""
        context_correction_accepted = False
        pending_context_correction = st.session_state.get("chat_pending_context_correction")
        normalized_context_reply = re.sub(
            r"[^a-z0-9 ]+",
            " ",
            display_topic_text.lower(),
        ).strip()
        should_check_context_match = True
        if isinstance(pending_context_correction, dict):
            correction_candidate = str(
                pending_context_correction.get("candidate") or ""
            ).strip()
            normalized_candidate = re.sub(
                r"[^a-z0-9 ]+",
                " ",
                correction_candidate.lower(),
            ).strip()
            if correction_candidate and (
                re.match(r"^(yes|yeah|yep|correct|right|sure|continue|go ahead)\b", normalized_context_reply)
                or normalized_context_reply == normalized_candidate
            ):
                topic_text = correction_candidate
                semantic_topic_text = correction_candidate
                context_correction_accepted = True
                should_check_context_match = False
            elif re.match(r"^(no|nope|incorrect|neither)\b", normalized_context_reply):
                should_check_context_match = False
            st.session_state.chat_pending_context_correction = None
        if should_check_context_match:
            contextual_match = find_contextual_topic_match(
                display_topic_text,
                _active_topic_context_candidates(),
            )
            if contextual_match:
                correction_candidate = str(
                    contextual_match.get("candidate") or ""
                ).strip()
                active_topic = _latest_structured_chat_topic()
                if correction_candidate:
                    normalized_active_topic = re.sub(
                        r"[^a-z0-9 ]+",
                        " ",
                        active_topic.lower(),
                    ).strip()
                    normalized_correction = re.sub(
                        r"[^a-z0-9 ]+",
                        " ",
                        correction_candidate.lower(),
                    ).strip()
                    context_correction_question = (
                        f"Did you mean {correction_candidate}"
                        + (
                            f" in relation to {active_topic}"
                            if active_topic and normalized_active_topic != normalized_correction
                            else ""
                        )
                        + "? I want to confirm before answering."
                    )
                    st.session_state.chat_pending_context_correction = {
                        "candidate": correction_candidate,
                        "source_query": display_topic_text,
                    }
        prior_response_mode = _latest_response_mode()
        explicit_question_map_request = _is_explicit_qm_prompt(
            display_topic_text
        )
        dialogue = None
        if not (forced_ks_topic or explicit_ks_topic or explicit_question_map_request
                or initial_answer_format_requested or learning_trail_action):
            dialogue = conversational_followup(
                display_topic_text, st.session_state.chat_root_direct_answer,
                st.session_state.chat_branch_answers or [], semantic_intent.get("intent"),
            )
        sticky_conversation_turn = should_preserve_conversation_context(
            user_text=display_topic_text,
            prior_response_mode=prior_response_mode,
            study_mode_established=bool(
                st.session_state.chat_study_mode_established
            ),
            requests_learning_map=substantive_learning_turn,
            explicit_question_map_request=explicit_question_map_request,
        )
        qm_confirmation_accepted = False
        qm_discussion_topic = ""
        start_discussion_topic = ""
        discussion_answer_request: Optional[Dict[str, Any]] = None
        discussion_freeform_followup = False
        contextual_previous_reply = _latest_assistant_conversation_reply()
        chat_user_profile = _refresh_chat_user_profile(display_topic_text)
        local_conversation_answer = _local_conversation_answer(
            display_topic_text,
            chat_user_profile,
        )
        topic_recommendation_request = _is_topic_recommendation_request(
            display_topic_text
        )
        recommended_topic = (
            "gradient descent" if topic_recommendation_request else ""
        )
        alternate_topic_recommendation = ""
        ini_product_answer = _chat_identity_answer(
            display_topic_text,
            chat_user_profile,
        ) or answer_ini_product_query(display_topic_text)
        ini_version_query = _looks_like_ini_version_query(display_topic_text)
        contextual_followup_topic = (
            _latest_meaningful_chat_topic()
            if (
                _is_ambiguous_context_followup(display_topic_text)
                and prior_response_mode != "conversation"
            )
            else ""
        )
        active_carm_context = st.session_state.get("chat_active_carm_context")
        if (
            not isinstance(active_carm_context, dict)
            and _latest_response_mode() == "carm"
        ):
            # Rebuild practical context from persisted response payloads. This
            # protects natural replies such as "I don't know" after a reload,
            # deployment restart, or reopening an older chat.
            persisted_direct_candidates: List[Dict[str, Any]] = []
            for prior_item in reversed(st.session_state.chat_branch_answers or []):
                if not isinstance(prior_item, dict) or prior_item.get("kind") != "direct":
                    continue
                prior_payload = prior_item.get("direct_answer") or {}
                if isinstance(prior_payload, dict):
                    persisted_direct_candidates.append(prior_payload)
            for prior_payload in (
                st.session_state.get("chat_direct_answer"),
                st.session_state.get("chat_root_direct_answer"),
            ):
                if isinstance(prior_payload, dict):
                    persisted_direct_candidates.append(prior_payload)

            for prior_payload in persisted_direct_candidates:
                if str(prior_payload.get("response_mode") or "").lower() != "carm":
                    continue
                prior_prompt = str(prior_payload.get("prompt") or "").strip()
                prior_answer = str(prior_payload.get("text") or "").strip()
                if not prior_prompt:
                    continue
                active_carm_context = {
                    "original_request": prior_prompt,
                    "resolved_request": prior_prompt[-2400:],
                    "last_answer": prior_answer[-3200:],
                    "context_intent": str(prior_payload.get("context_intent") or ""),
                }
                st.session_state.chat_active_carm_context = active_carm_context
                break
        used_active_carm_context = False

        pending_qm = st.session_state.get("chat_pending_qm_confirmation")
        if isinstance(pending_qm, dict):
            normalized_reply = re.sub(r"[^a-z0-9 ]+", " ", display_topic_text.lower()).strip()
            original_topic = (pending_qm.get("topic") or "").strip()
            if re.match(r"^(yes|yeah|yep|sure|okay|ok|please|go ahead|do it|generate)\b", normalized_reply):
                if original_topic:
                    topic_text = original_topic
                    semantic_topic_text = original_topic
                    qm_confirmation_accepted = True
            elif re.match(
                r"^(?:no|nope|not this|something else|anything else|another|"
                r"another one|different|different topic|suggest another)\b",
                normalized_reply,
            ):
                alternate_topic_recommendation = _next_topic_recommendation(
                    original_topic
                )
                recommended_topic = alternate_topic_recommendation
            if qm_confirmation_accepted:
                st.session_state.chat_study_mode_established = True
            st.session_state.chat_pending_qm_confirmation = None

        internal_qm_action = False
        pending_discussion_action = st.session_state.get("chat_pending_discussion_action")
        if isinstance(pending_discussion_action, dict):
            action_reply = re.sub(r"[^a-z0-9 ]+", " ", display_topic_text.lower()).strip()
            action_topic = (pending_discussion_action.get("topic") or "").strip()
            if re.match(r"^(generate|question map|create|build|make)\b", action_reply):
                topic_text = action_topic
                semantic_topic_text = action_topic
                qm_confirmation_accepted = True
                internal_qm_action = True
                st.session_state.chat_study_mode_established = True
            elif re.match(r"^(continue discussion|continue|discuss|discussion)\b", action_reply):
                start_discussion_topic = action_topic
                st.session_state.chat_study_mode_established = True
            st.session_state.chat_pending_discussion_action = None

        active_discussion = st.session_state.get("chat_active_discussion")
        if (
            isinstance(active_discussion, dict)
            and not start_discussion_topic
            and not substantive_learning_turn
        ):
            questions = list(active_discussion.get("questions") or [])[:3]
            normalized_discussion_reply = re.sub(
                r"[^a-z0-9 ]+", " ", display_topic_text.lower()
            ).strip()
            selected_index: Optional[int] = None
            if re.fullmatch(r"[1-3]", normalized_discussion_reply):
                candidate = int(normalized_discussion_reply) - 1
                if candidate < len(questions):
                    selected_index = candidate
            elif normalized_discussion_reply == "next question":
                selected_index = min(int(active_discussion.get("current_index", -1)) + 1, len(questions) - 1)
            elif normalized_discussion_reply in {"previous question", "previous answer"}:
                selected_index = max(int(active_discussion.get("current_index", 0)) - 1, 0)
            elif normalized_discussion_reply == "next question set":
                next_set = int(active_discussion.get("set_number", 1)) + 1
                active_discussion.update(
                    {
                        "set_number": next_set,
                        "questions": _discussion_questions_for(
                            active_discussion.get("topic") or "this topic",
                            next_set,
                        ),
                        "current_index": -1,
                        "awaiting_option_index": None,
                    }
                )
                st.session_state.chat_active_discussion = active_discussion
                start_discussion_topic = active_discussion.get("topic") or "this topic"
            elif normalized_discussion_reply == "explain more":
                selected_index = int(active_discussion.get("current_index", 0))
                if 0 <= selected_index < len(questions):
                    discussion_answer_request = {
                        "index": selected_index,
                        "question": questions[selected_index],
                        "expand": True,
                    }
            elif isinstance(active_discussion.get("awaiting_option_index"), int):
                selected_index = int(active_discussion.get("awaiting_option_index"))
                if 0 <= selected_index < len(questions):
                    discussion_answer_request = {
                        "index": selected_index,
                        "question": questions[selected_index],
                        "option": display_topic_text,
                    }
                    active_discussion["awaiting_option_index"] = None

            if selected_index is not None and discussion_answer_request is None:
                if selected_index == 0 and "—" in questions[selected_index]:
                    active_discussion["awaiting_option_index"] = selected_index
                    active_discussion["current_index"] = selected_index
                    st.session_state.chat_active_discussion = active_discussion
                    discussion_answer_request = {
                        "index": selected_index,
                        "question": questions[selected_index],
                        "clarify_only": True,
                    }
                else:
                    discussion_answer_request = {
                        "index": selected_index,
                        "question": questions[selected_index],
                    }
                    if normalized_discussion_reply in {"previous question", "previous answer"}:
                        cached_answer = (active_discussion.get("answers") or {}).get(
                            str(selected_index)
                        )
                        if cached_answer:
                            discussion_answer_request["reuse_answer"] = cached_answer

            if (
                discussion_answer_request is None
                and not start_discussion_topic
                and re.search(
                    r"\b(you|your|yours|we|our|ours|this|that|it)\b",
                    normalized_discussion_reply,
                )
                and len(normalized_discussion_reply.split()) <= 24
            ):
                discussion_freeform_followup = True

        if not discussion_freeform_followup:
            general_reply = re.sub(
                r"[^a-z0-9 ]+", " ", display_topic_text.lower()
            ).strip()
            if (
                not substantive_learning_turn
                and re.search(
                    r"\b(you|your|yours|we|our|ours|this|that|it)\b",
                    general_reply,
                )
                and len(general_reply.split()) <= 24
                and not re.search(
                    r"\b(question map|qmap|generate|create|build|teach me|explain)\b",
                    general_reply,
                )
            ):
                discussion_freeform_followup = True

        if (
            not discussion_freeform_followup
            and not substantive_learning_turn
            and not qm_confirmation_accepted
            and _looks_like_answer_to_last_question(
                display_topic_text,
                contextual_previous_reply,
            )
        ):
            discussion_freeform_followup = True

        if (
            _is_ambiguous_context_followup(display_topic_text)
            and prior_response_mode == "conversation"
            and not qm_confirmation_accepted
        ):
            discussion_freeform_followup = True

        if sticky_conversation_turn and not qm_confirmation_accepted:
            discussion_freeform_followup = True

        # A short reply such as "VSCode" answers InI's previous MCP-host
        # clarification; it must not be misrouted as a brand-new learning topic.
        pending_context = st.session_state.get("chat_pending_context_clarification")
        if isinstance(pending_context, dict):
            reply_words = re.findall(r"[A-Za-z0-9+#.-]+", display_topic_text)
            if 0 < len(reply_words) <= 14 and not self_contained_request:
                original_request = (pending_context.get("original_request") or "").strip()
                topic_text = (
                    f"{original_request} The application or tool specified by the user is "
                    f"{display_topic_text}."
                ).strip()
            st.session_state.chat_pending_context_clarification = None

        # CARM keeps the active practical goal across natural short replies.
        # This is intentionally semantic/structural rather than a list of
        # expected values such as operating systems or transport names.
        elif isinstance(active_carm_context, dict):
            contextual_short_reply = should_continue_practical_context(
                display_topic_text,
                original_request=str(active_carm_context.get("original_request") or ""),
                resolved_request=str(active_carm_context.get("resolved_request") or ""),
                last_answer=str(active_carm_context.get("last_answer") or ""),
            )

            if contextual_short_reply:
                resolved_request = (
                    active_carm_context.get("resolved_request")
                    or active_carm_context.get("original_request")
                    or ""
                ).strip()
                previous_tail = (active_carm_context.get("last_answer") or "").strip()[-1600:]
                topic_text = (
                    f"Continue this active practical request: {resolved_request}\n\n"
                    f"The end of InI's previous answer was:\n{previous_tail}\n\n"
                    f"The user's latest natural-language reply is: {display_topic_text}\n"
                    "Interpret that reply as context for the active request, answer what it implies, "
                    "and do not treat it as a new standalone learning topic."
                ).strip()
                used_active_carm_context = True
            else:
                st.session_state.chat_active_carm_context = None

        # A Knowledge Structure button is a typed application action, not a
        # sentence for the conversation router to interpret. Restore its
        # immutable source topic after all conversational-context processing.
        if forced_ks_topic:
            topic_text = forced_ks_topic
            semantic_topic_text = forced_ks_topic
            discussion_freeform_followup = False
            contextual_followup_topic = ""
            local_conversation_answer = None
            ini_product_answer = None

        if not topic_text.strip():
            return
        capability_boundary = assess_capability(topic_text)
        if capability_boundary:
            # A boundary ends any half-finished learning route. A later
            # confirmation such as "go ahead" must not bypass it.
            st.session_state.chat_active_capability_boundary = {
                "domain": capability_boundary.domain,
                "source_topic": topic_text,
            }
            st.session_state.chat_pending_context_clarification = None
            st.session_state.chat_pending_qm_confirmation = None
            st.session_state.chat_pending_discussion_action = None
        try:
            current_sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid

            # Recording is independent of intent and response generation. A
            # greeting, typo, repeated message, or failed request remains part
            # of the user's permanent session record exactly as submitted.
            if not internal_qm_action and not _submitted_text():
                _record_chat_query(display_topic_text, "interrogate")
            current_sid = _persist_new_chat_session(current_sid)

            st.session_state.chat_popup_sid = None
            _reset_query_to_page("chat")

            spinner_context = (
                st.spinner("Generating question map... may take some time.")
                if show_spinner
                else nullcontext()
            )
            with spinner_context:
                if learning_trail_action:
                    data = {
                        "categories": {}, "followups": [], "intent": "learning_trail",
                        "should_answer_direct": True, "response_mode": "conversation",
                        "context_intent": "learning_trail", "needs_clarification": False,
                        "profile_prompt": learning_trail_action["topic"],
                        "topic_profile": {"Subject": learning_trail_action["topic"]},
                        "direct_answer_prompt": continuation_prompt(
                            learning_trail_action["action"], learning_trail_action["topic"],
                            learning_trail_action["answer"],
                        ),
                    }
                elif abbreviation_clarification(display_topic_text) and not resolved_term:
                    data = {
                        "categories": {}, "followups": [],
                        "intent": "abbreviation_clarification",
                        "should_answer_direct": False,
                        "response_mode": "conversation", "context_intent": "conversation",
                        "needs_clarification": False, "suppress_profile": True,
                        "reply": abbreviation_clarification(display_topic_text),
                    }
                elif capability_boundary:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "capability_boundary",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "unsupported_domain",
                        "needs_clarification": False,
                        "suppress_profile": True,
                        "reply": capability_boundary.reply,
                    }
                elif forced_ks_topic:
                    data = knowledge_structure_map_for_action(
                        forced_ks_topic,
                        forced_knowledge_structure_data,
                        fetch_interrogate,
                    )
                    if any(bool(items) for items in (data.get("categories") or {}).values()):
                        data["knowledge_structure_rendered"] = True
                        data["response_mode"] = "knowledge_structure"
                        data["profile_prompt"] = forced_ks_topic
                    else:
                        # An explicit button action must never become a normal
                        # answer about the button label when generation fails.
                        data = {
                            "topic": forced_ks_topic,
                            "categories": {},
                            "intent": "knowledge_structure_unavailable",
                            "response_mode": "knowledge_structure_unavailable",
                            "should_answer_direct": False,
                            "suppress_profile": True,
                            "reply": (
                                f"I couldn't build a reliable Knowledge Structure for "
                                f"{forced_ks_topic} right now. Please try again."
                            ),
                        }
                elif dialogue and not used_active_carm_context and not ini_product_answer:
                    data = dialogue
                elif context_correction_question:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "context_topic_correction",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "active_topic",
                        "needs_clarification": False,
                        "suppress_profile": True,
                        "reply": context_correction_question,
                    }
                elif alternate_topic_recommendation:
                    st.session_state.chat_pending_qm_confirmation = {
                        "topic": alternate_topic_recommendation,
                    }
                    data = {
                        "categories": {},
                        "followups": ["Generate Question Map"],
                        "intent": "topic_recommendation",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "conversation",
                        "needs_clarification": True,
                        "hide_clarification_title": True,
                        "suppress_profile": False,
                        "reply": _topic_recommendation_copy(
                            alternate_topic_recommendation
                        ),
                    }
                elif used_active_carm_context:
                    # The latest message may look conversational in isolation
                    # (for example, "I don't know"), but it belongs to the
                    # active practical request. Route the reconstructed request
                    # through CARM before any standalone conversation shortcut.
                    data = fetch_interrogate(topic_text)
                elif (
                    local_conversation_answer
                    and not substantive_learning_turn
                    and not ini_product_answer
                    and not ini_version_query
                ):
                    # Local conversational copy is subordinate to the central
                    # turn decision.  It must never intercept a positively
                    # identified learning transition simply because it can
                    # produce a plausible short reply.
                    if topic_recommendation_request:
                        st.session_state.chat_pending_qm_confirmation = {
                            "topic": "gradient descent",
                        }
                    data = {
                        "categories": {},
                        "followups": (
                            ["Generate Question Map"]
                            if topic_recommendation_request
                            else []
                        ),
                        "intent": (
                            "affirmation"
                            if _is_positive_acknowledgement(display_topic_text)
                            else "local_conversation"
                        ),
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "conversation",
                        "needs_clarification": topic_recommendation_request,
                        "hide_clarification_title": topic_recommendation_request,
                        "suppress_profile": False,
                        "reply": local_conversation_answer,
                    }
                elif ini_product_answer:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "ini_product_info",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "ini_product",
                        "needs_clarification": False,
                        "suppress_profile": False,
                        "reply": ini_product_answer,
                    }
                elif ini_version_query:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "ini_version_info",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "ini_product",
                        "needs_clarification": False,
                        "suppress_profile": False,
                        "reply": (
                            "InI.ai v0.1.8 adds Google sign-in, account-owned conversations, PostgreSQL "
                            "storage support, account controls, clearer subject choices, contextual Learning "
                            "trail actions, bounded NASA and USGS notes, and answer and interface reliability "
                            "improvements. It was released on October 31, 2026. InI remains in alpha."
                        ),
                    }
                elif start_discussion_topic:
                    existing_discussion = st.session_state.get("chat_active_discussion")
                    if not isinstance(existing_discussion, dict) or (
                        existing_discussion.get("topic") != start_discussion_topic
                    ):
                        existing_discussion = {
                            "topic": start_discussion_topic,
                            "set_number": 1,
                            "questions": _discussion_questions_for(start_discussion_topic, 1),
                            "current_index": -1,
                            "awaiting_option_index": None,
                            "answers": {},
                        }
                    st.session_state.chat_active_discussion = existing_discussion
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "continue_discussion",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "",
                        "needs_clarification": False,
                        "reply": "Choose one of the three discussion directions below, or type its number in the input bar.",
                        "suppress_profile": True,
                    }
                elif discussion_answer_request:
                    discussion_topic = (
                        (st.session_state.get("chat_active_discussion") or {}).get("topic")
                        or "this topic"
                    )
                    selected_question = discussion_answer_request.get("question") or ""
                    if discussion_answer_request.get("clarify_only"):
                        data = {
                            "categories": {},
                            "followups": [],
                            "intent": "discussion_option_clarification",
                            "should_answer_direct": False,
                            "response_mode": "conversation",
                            "context_intent": "",
                            "needs_clarification": False,
                            "reply": "Which direction would you like—core concepts, mechanisms, applications, or limitations? Type the option below.",
                            "suppress_profile": True,
                        }
                    elif discussion_answer_request.get("reuse_answer"):
                        data = {
                            "categories": {},
                            "followups": [],
                            "intent": "discussion_answer",
                            "should_answer_direct": False,
                            "response_mode": "discussion_answer",
                            "context_intent": "",
                            "needs_clarification": False,
                            "reply": discussion_answer_request.get("reuse_answer") or "",
                        }
                    else:
                        line_limit = 20 if discussion_answer_request.get("expand") else 10
                        option_context = discussion_answer_request.get("option") or ""
                        data = {
                            "categories": {},
                            "followups": [],
                            "intent": "discussion_answer",
                            "should_answer_direct": True,
                            "response_mode": "discussion_answer",
                            "context_intent": "",
                            "needs_clarification": False,
                            "direct_answer_prompt": (
                                f"Answer this discussion question about {discussion_topic}: {selected_question}\n"
                                + (f"The user selected this direction: {option_context}.\n" if option_context else "")
                                + f"Use no more than {line_limit} concise lines. Be clear, specific, and conversational."
                            ),
                        }
                elif qm_discussion_topic:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "topic_discussion",
                        "should_answer_direct": True,
                        "response_mode": "conversation",
                        "context_intent": "",
                        "needs_clarification": False,
                        "direct_answer_prompt": (
                            "Hold a natural, intelligent conversation about "
                            f"{qm_discussion_topic}. Give a concise orientation, then ask exactly "
                            "one useful question about which aspect interests the user. Do not create "
                            "a Question Map and do not sound like a textbook."
                        ),
                    }
                    topic_text = qm_discussion_topic
                elif contextual_followup_topic:
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "context_clarification",
                        "should_answer_direct": False,
                        "response_mode": "conversation",
                        "context_intent": "active_topic",
                        "needs_clarification": True,
                        "suppress_profile": True,
                        "reply": (
                            f"What would you like to explore further about {contextual_followup_topic}—"
                            "how it works, its performance, practical uses, or another aspect?"
                        ),
                    }
                elif discussion_freeform_followup and not substantive_learning_turn:
                    discussion_topic = (
                        (st.session_state.get("chat_active_discussion") or {}).get("topic")
                        or st.session_state.chat.get("topic")
                        or st.session_state.get("chat_root_topic")
                        or "the active conversation"
                    )
                    if sticky_conversation_turn:
                        conversation_instruction = (
                            "Continue the established casual conversation. "
                            + (
                                f"InI's immediately preceding response was: {contextual_previous_reply}\n"
                                if contextual_previous_reply
                                else ""
                            )
                            + f"The user said: {display_topic_text}\n"
                            "Respond naturally to the user's meaning in context. Do not reinterpret an "
                            "ordinary social turn as a learning topic, diagnostic request, or Question Map. "
                            "Keep the reply proportionate and conversational. If the user asks an ordinary "
                            "factual question, answer it naturally without pretending a new conversation began. "
                            "Speak honestly as InI: never claim a body, offline activities, personal experiences, "
                            "human memories, or events that did not occur in this conversation. "
                            "If the user asks for more detail, an example, or an expansion, provide it "
                            "immediately from the active context; do not answer with another menu of choices, "
                            "do not invent fixed counts or features, and do not end by asking another question."
                        )
                    else:
                        conversation_instruction = (
                            f"Continue the active conversation about {discussion_topic}. "
                            + (
                                f"InI's immediately preceding response was: {contextual_previous_reply}\n"
                                if contextual_previous_reply
                                else ""
                            )
                            + f"The user said: {display_topic_text}\n"
                            "Respond naturally to what they mean in this conversation. Preserve context, "
                            "use a warm concise tone, and briefly bridge the change from the previous topic "
                            "when the user moves back into casual conversation. Do not sound as though a new "
                            "conversation has started. Do not create an Introduction, Suggested Follow-ups, "
                            "or Question Map. If the message is about you, answer as InI rather than defining "
                            "the user's words. If the user asks for more detail, an example, or an expansion, "
                            "provide it immediately from the active context; do not answer with another menu of choices, "
                            "do not invent fixed counts or features, and do not end by asking another question."
                        )
                    data = {
                        "categories": {},
                        "followups": [],
                        "intent": "discussion_freeform_followup",
                        "should_answer_direct": True,
                        "response_mode": "conversation",
                        "context_intent": "active_discussion",
                        "needs_clarification": False,
                        "suppress_profile": True,
                        "direct_answer_prompt": conversation_instruction,
                    }
                else:
                    data = fetch_interrogate(semantic_topic_text)
                if data.get("categories"):
                    # Preserve the initiating user text, not the generated
                    # topic name or a later 'Open Knowledge Structure' action.
                    data.setdefault("source_query", forced_ks_topic or display_topic_text)
                if context_correction_accepted and not (data.get("categories") or {}):
                    data["intent"] = "context_topic_correction_accepted"
                    data["context_intent"] = "active_topic"
                    data["suppress_profile"] = True
                st.session_state.chat["topic"] = semantic_topic_text

                if "chat_bottom_topic_input" in st.session_state:
                    del st.session_state["chat_bottom_topic_input"]

                has_existing_root = bool(
                    current_sid
                    and st.session_state.chat_loaded_sid == current_sid
                    and _session_has_existing_root()
                )

                # -------------------------------------------------
                # Intent-layer / direct-answer / conversational path
                # -------------------------------------------------
                if not (data.get("categories") or {}):
                    followups = data.get("followups") or []
                    intent_name = (data.get("intent") or "").strip().lower()
                    should_answer_direct = bool(data.get("should_answer_direct", False))
                    response_mode = (data.get("response_mode") or "standard").strip().lower()
                    context_intent = (data.get("context_intent") or "").strip().lower()

                    # A failed Question Map generation must not collapse a
                    # legitimate educational query into casual chat. The
                    # learner still gets a direct answer, three useful next
                    # directions, and an on-demand opportunity to retry the
                    # complete structure.
                    full_factual_learning_answer = bool(
                        intent_name == "direct_factual_query"
                        and self_contained_request
                        and should_answer_direct
                        and response_mode not in {"carm", "conversation", "discussion_answer"}
                        and not data.get("needs_clarification")
                        and not _looks_like_live_local_query(display_topic_text)
                    )
                    if intent_name == "unsupported_learning_topic" or full_factual_learning_answer:
                        explicit_learning_fallback = bool(
                            re.match(
                                r"^(?:what|why|how|when|where|which)\s+|"
                                r"^(?:explain|compare|describe|define|teach)\b",
                                re.sub(
                                    r"\s+",
                                    " ",
                                    display_topic_text.casefold(),
                                ).strip(),
                            )
                        )
                        question_limit = question_intelligence_limit(
                            display_topic_text
                        )
                        direct_resp = fetch_study_full(
                            resolved_term or display_topic_text,
                            profile_context=data.get("topic_profile"),
                            mode="clear",
                            max_rounds=1,
                        )
                        reply = (direct_resp.get("answer") or "").strip() or (
                            data.get("reply") or "No answer generated."
                        ).strip()
                        followups = _dedupe_followups([
                            *(direct_resp.get("followups") or []),
                            *fallback_learning_questions(resolved_term or display_topic_text, limit=question_limit),
                        ])[:question_limit]
                        direct_payload = {
                            "prompt": display_topic_text,
                            "text": reply,
                            "incomplete": bool(direct_resp.get("incomplete")),
                            "stop_reason": direct_resp.get("stop_reason") or None,
                            "mode": "clear",
                            "followups": followups,
                            "intent": "topic_explore",
                            "should_answer_direct": True,
                            # Explicit learning questions retain the complete
                            # IA presentation when map generation fails;
                            # uncertain conversational fragments keep their
                            # original conversation fallback.
                            "response_mode": (
                                "standard"
                                if explicit_learning_fallback
                                else response_mode
                            ),
                            "context_intent": "learning",
                            "show_followups": True,
                            "question_intelligence": True,
                            "question_intelligence_count": len(followups),
                            "needs_clarification": False,
                            "suppress_profile": False,
                            "profile_prompt": resolved_term or display_topic_text,
                            "topic_profile": data.get("topic_profile"),
                            "knowledge_structure_available": True,
                            "knowledge_structure_topic": (
                                data.get("topic") or display_topic_text
                            ),
                            "ks_suitability": assess_ks_suitability(
                                display_topic_text,
                                {"categories": {"fallback": followups}},
                            ),
                            "ts": now_label(),
                        }
                        if has_existing_root:
                            _append_nc_message(display_topic_text, direct_payload, "direct")
                            _persist_new_chat_session(current_sid)
                            st.rerun()
                            return

                        st.session_state.chat["topic"] = display_topic_text
                        st.session_state.chat_root_topic = display_topic_text
                        st.session_state.chat["interrogate"] = None
                        st.session_state.chat["illustrate"] = None
                        st.session_state.chat_intro = ""
                        st.session_state.chat_direct_answer = direct_payload
                        st.session_state.chat_answers = {}
                        st.session_state.chat_followups = {}
                        st.session_state.chat_open_questions = set()
                        st.session_state.chat_visited_questions = set()
                        st.session_state.chat_root_interrogate = None
                        st.session_state.chat_root_illustrate = None
                        st.session_state.chat_root_intro = ""
                        st.session_state.chat_root_direct_answer = direct_payload
                        st.session_state.chat_root_answers = {}
                        st.session_state.chat_root_followups = {}
                        st.session_state.chat_root_open_questions = set()
                        st.session_state.chat_root_visited_questions = set()
                        _persist_new_chat_session(current_sid)
                        st.rerun()
                        return

                    is_live_local_query = (
                        response_mode not in {"carm", "conversation"}
                        and _looks_like_live_local_query(topic_text)
                    )

                    if bool(data.get("needs_clarification")) and response_mode == "carm":
                        st.session_state.chat_pending_context_clarification = {
                            "original_request": display_topic_text,
                            "context_intent": context_intent,
                        }
                    else:
                        st.session_state.chat_pending_context_clarification = None

                    if should_answer_direct:
                        if is_live_local_query:
                            reply = (
                                "I can recognize this as a direct factual query, but live or location-specific "
                                "rates need a current data source. In v0, ask me to explain the topic, or use a "
                                "fully sourced query once live data is connected."
                            )
                            followups = []
                            answer_incomplete = False
                            answer_stop_reason = None
                            mode_name = "focused"
                        else:
                            answer_prompt = (data.get("direct_answer_prompt") or semantic_topic_text).strip()
                            generation_mode = (
                                "conversation" if response_mode == "conversation" else "carm"
                            )
                            direct_resp = fetch_study_full(
                                answer_prompt,
                                mode=generation_mode,
                                max_rounds=1 if generation_mode == "conversation" else 2,
                                profile_context=data.get("topic_profile"),
                            )
                            reply = (direct_resp.get("answer") or "").strip() or "No answer generated."
                            followups = direct_resp.get("followups") or followups
                            answer_incomplete = bool(direct_resp.get("incomplete"))
                            answer_stop_reason = direct_resp.get("stop_reason") or None
                            mode_name = generation_mode
                    else:
                        reply = (data.get("reply") or "").strip() or "Send a topic to explore."
                        answer_incomplete = False
                        answer_stop_reason = None
                        mode_name = "focused"

                    # Repair a rare malformed contraction produced by compact
                    # conversational generations before it reaches the UI.
                    reply = re.sub(r"\bI[’']l\b", "I'll", reply)
                    if response_mode == "conversation":
                        reply = ensure_honest_ai_voice(display_topic_text, reply)

                    show_followups = (
                        (should_answer_direct or bool(data.get("needs_clarification")))
                        and not is_live_local_query
                    )
                    if intent_name == "smalltalk":
                        followups = []
                        show_followups = False

                    direct_payload = {
                        "prompt": display_topic_text,
                        "text": reply,
                        "incomplete": answer_incomplete,
                        "stop_reason": answer_stop_reason,
                        "mode": mode_name,
                        "followups": followups,
                        "intent": (
                            "topic_recommendation"
                            if recommended_topic
                            else intent_name
                        ),
                        "should_answer_direct": should_answer_direct,
                        "response_mode": response_mode,
                        "context_intent": context_intent,
                        "show_followups": show_followups,
                        "needs_clarification": bool(data.get("needs_clarification")),
                        "profile_prompt": resolved_term or data.get("profile_prompt") or (
                            recommended_topic
                            if recommended_topic
                            else qm_discussion_topic
                            or (
                                semantic_topic_text
                                if initial_answer_format_requested
                                else display_topic_text
                            )
                        ),
                        "topic_profile": data.get("topic_profile"),
                        "learning_trail_source": (learning_trail_action or {}).get("topic", ""),
                        "learning_trail_action_kind": (learning_trail_action or {}).get("action", ""),
                        # A contextual CARM reply belongs to the existing
                        # implementation guide; repeating a new Topic Profile
                        # would incorrectly label replies such as "I don't
                        # know" as standalone subjects.
                        "suppress_profile": bool(
                            data.get("suppress_profile", False)
                            or used_active_carm_context
                        ),
                        "show_action_buttons": bool(qm_discussion_topic),
                        "clarification_title": (
                            "Choose how to continue"
                            if qm_discussion_topic
                            else str(data.get("clarification_title") or "")
                        ),
                        "hide_clarification_title": bool(
                            data.get("hide_clarification_title", False)
                        ),
                        "knowledge_structure_available": False,
                        "explain_ks_decision": bool(
                            response_mode not in {"conversation", "discussion_answer"}
                            and _looks_like_live_local_query(display_topic_text)
                        ),
                        "discussion_answer": (
                            {
                                "topic": (
                                    (st.session_state.get("chat_active_discussion") or {}).get("topic")
                                    or ""
                                ),
                                "question": discussion_answer_request.get("question") or "",
                                "index": int(discussion_answer_request.get("index", 0)),
                                "count": len(
                                    (st.session_state.get("chat_active_discussion") or {}).get("questions")
                                    or []
                                ),
                                "expanded_answer": bool(discussion_answer_request.get("expand")),
                            }
                            if discussion_answer_request and not discussion_answer_request.get("clarify_only")
                            else None
                        ),
                        "ts": now_label(),
                    }

                    if qm_discussion_topic:
                        direct_payload["followups"] = [
                            "Generate a Question Map",
                            "Continue Discussion",
                        ]
                        direct_payload["show_followups"] = True
                        st.session_state.chat_pending_discussion_action = {
                            "topic": qm_discussion_topic,
                        }
                    elif discussion_answer_request and not discussion_answer_request.get("clarify_only"):
                        active_state = st.session_state.get("chat_active_discussion") or {}
                        answer_index = int(discussion_answer_request.get("index", 0))
                        active_state["current_index"] = answer_index
                        active_state["awaiting_option_index"] = None
                        answers = active_state.setdefault("answers", {})
                        answers[str(answer_index)] = reply
                        st.session_state.chat_active_discussion = active_state

                    if (
                        response_mode == "conversation"
                        and intent_name not in {
                            "topic_discussion",
                            "continue_discussion",
                            "discussion_option_clarification",
                            "question_map_confirmation",
                            "context_clarification",
                        }
                    ):
                        st.session_state.chat_study_mode_established = False

                    if response_mode == "carm" and not bool(data.get("needs_clarification")):
                        if used_active_carm_context and isinstance(active_carm_context, dict):
                            base_request = (
                                active_carm_context.get("resolved_request")
                                or active_carm_context.get("original_request")
                                or ""
                            ).strip()
                            resolved_request = (
                                f"{base_request} User additionally specified: {display_topic_text}."
                            ).strip()
                        else:
                            resolved_request = semantic_topic_text

                        st.session_state.chat_active_carm_context = {
                            "original_request": resolved_request,
                            "resolved_request": resolved_request[-2400:],
                            "last_answer": reply[-3200:],
                            "context_intent": context_intent,
                        }
                    elif response_mode != "carm":
                        st.session_state.chat_active_carm_context = None

                    if has_existing_root:
                        _append_nc_message(
                            display_topic_text,
                            direct_payload,
                            "direct",
                        )
                        _persist_new_chat_session(current_sid)
                        st.rerun()
                        return
                    


                    st.session_state.chat["topic"] = display_topic_text
                    st.session_state.chat_root_topic = display_topic_text
                    st.session_state.chat["interrogate"] = None
                    st.session_state.chat["illustrate"] = None
                    st.session_state.chat_intro = ""
                    st.session_state.chat_direct_answer = direct_payload

                    st.session_state.chat_answers = {}
                    st.session_state.chat_followups = {}
                    st.session_state.chat_open_questions = set()
                    st.session_state.chat_visited_questions = set()

                    st.session_state.chat_root_interrogate = None
                    st.session_state.chat_root_illustrate = None
                    st.session_state.chat_root_intro = ""
                    st.session_state.chat_root_direct_answer = direct_payload
                    st.session_state.chat_root_answers = {}
                    st.session_state.chat_root_followups = {}
                    st.session_state.chat_root_open_questions = set()
                    st.session_state.chat_root_visited_questions = set()

                    _persist_new_chat_session(current_sid)
                    st.rerun()
                    return

                # -------------------------------------------------
                # Real topic -> question-map path
                # -------------------------------------------------
                st.session_state.chat_pending_context_clarification = None
                st.session_state.chat_active_carm_context = None
                resolved_learning_topic = str(
                    resolved_term or data.get("topic") or semantic_topic_text
                ).strip()
                ks_suitability = assess_ks_suitability(
                    resolved_term or display_topic_text,
                    data,
                )
                explicit_qm_request = explicit_question_map_request
                if (
                    ks_suitability != KS_EXPLICIT
                    and not explicit_qm_request
                    and not qm_confirmation_accepted
                ):
                    # The existing Question Map remains the source landscape;
                    # expose only a few diverse questions during ordinary
                    # conversation and reveal the full KS only on request.
                    response_learning_prompt = (
                        resolved_learning_topic
                        if initial_answer_format_requested or resolved_term
                        else display_topic_text
                    )
                    direct_resp = fetch_study_full(
                        response_learning_prompt,
                        mode="clear",
                        max_rounds=1,
                        profile_context=data.get("topic_profile"),
                    )
                    direct_text = (
                        direct_resp.get("answer") or ""
                    ).strip() or "No answer generated."
                    question_limit = question_intelligence_limit(
                        response_learning_prompt
                    )
                    lightweight_questions = select_lightweight_questions(
                        response_learning_prompt,
                        data.get("categories") or {},
                        limit=question_limit,
                    )
                    lightweight_questions = guided_questions(data, question_limit, lightweight_questions)
                    direct_payload = {
                        "prompt": display_topic_text,
                        "text": direct_text,
                        "incomplete": bool(direct_resp.get("incomplete")),
                        "stop_reason": direct_resp.get("stop_reason") or None,
                        "mode": "clear",
                        "followups": lightweight_questions,
                        "intent": data.get("intent") or "topic_explore",
                        "should_answer_direct": True,
                        "response_mode": "conversation",
                        "context_intent": data.get("response_intent") or "learning",
                        "show_followups": bool(lightweight_questions),
                        "question_intelligence": True,
                        "question_intelligence_count": len(
                            lightweight_questions
                        ),
                        "needs_clarification": False,
                        # Educational answers keep their Topic Profile even
                        # when the full Knowledge Structure is deferred.
                        "suppress_profile": False,
                        "profile_prompt": resolved_learning_topic,
                        "topic_profile": data.get("topic_profile"),
                        "knowledge_structure_available": True,
                        "knowledge_structure_topic": resolved_learning_topic,
                        "knowledge_structure_data": data,
                        "ks_suitability": ks_suitability,
                        "ts": now_label(),
                    }
                    st.session_state.chat_study_mode_established = False

                    if has_existing_root:
                        _append_nc_message(
                            display_topic_text,
                            direct_payload,
                            "direct",
                        )
                        _persist_new_chat_session(current_sid)
                        st.rerun()
                        return

                    st.session_state.chat["topic"] = display_topic_text
                    st.session_state.chat_root_topic = display_topic_text
                    st.session_state.chat["interrogate"] = None
                    st.session_state.chat["illustrate"] = None
                    st.session_state.chat_intro = ""
                    st.session_state.chat_direct_answer = direct_payload
                    st.session_state.chat_answers = {}
                    st.session_state.chat_followups = {}
                    st.session_state.chat_open_questions = set()
                    st.session_state.chat_visited_questions = set()
                    st.session_state.chat_root_interrogate = None
                    st.session_state.chat_root_illustrate = None
                    st.session_state.chat_root_intro = ""
                    st.session_state.chat_root_direct_answer = direct_payload
                    st.session_state.chat_root_answers = {}
                    st.session_state.chat_root_followups = {}
                    st.session_state.chat_root_open_questions = set()
                    st.session_state.chat_root_visited_questions = set()
                    _persist_new_chat_session(current_sid)
                    st.rerun()
                    return

                if (
                    has_existing_root
                    and prior_response_mode == "conversation"
                    and not st.session_state.chat_study_mode_established
                    and not explicit_qm_request
                    and not qm_confirmation_accepted
                ):
                    # Apply extraction until the topic stabilizes. Streamlit
                    # can retain an already-imported helper across hot reloads;
                    # repeated application also handles stacked instructions
                    # such as "can you explain artificial intelligence" even
                    # when the first pass removes only "can you".
                    clarification_topic = semantic_topic_text
                    for _ in range(4):
                        extracted_topic = extract_learning_topic(
                            clarification_topic
                        ).strip()
                        if (
                            not extracted_topic
                            or extracted_topic.casefold()
                            == clarification_topic.casefold()
                        ):
                            break
                        clarification_topic = extracted_topic
                    clarification_text = (
                        f"That sounds like a shift to a learning topic. Would you like me to "
                        f"generate a Question Map for {clarification_topic}?"
                    )
                    clarification_payload = {
                        "prompt": display_topic_text,
                        "text": clarification_text,
                        "incomplete": False,
                        "stop_reason": None,
                        "mode": "conversation",
                        "followups": ["Generate Question Map"],
                        "intent": "question_map_confirmation",
                        "should_answer_direct": True,
                        "response_mode": "conversation",
                        "context_intent": "",
                        "show_followups": True,
                        "needs_clarification": True,
                        "suppress_profile": True,
                        "clarification_title": "Question Map",
                        "hide_clarification_title": True,
                        "ts": now_label(),
                    }
                    st.session_state.chat_pending_qm_confirmation = {
                        "topic": clarification_topic,
                    }
                    _append_nc_message(display_topic_text, clarification_payload, "direct")
                    _persist_new_chat_session(current_sid)
                    st.rerun()
                    return
                st.session_state.chat_active_discussion = None
                if has_existing_root:
                    st.session_state.chat_study_mode_established = True
                    intro_topic = (
                        display_topic_text
                        if re.search(
                            r"\b(compare|comparison|contrast|difference\s+between|versus|vs\.?)\b",
                            display_topic_text,
                            flags=re.IGNORECASE,
                        )
                        else resolved_learning_topic
                    )
                    intro_resp = fetch_study_full(
                        intro_topic,
                        mode="intro",
                        max_rounds=0,
                        profile_context=data.get("topic_profile"),
                    )
                    intro = intro_resp.get("answer", "").strip()
                    _append_interrogate_branch(
                        resolved_learning_topic,
                        data,
                        intro,
                        hide_user_topic=internal_qm_action,
                        prompt_text=display_topic_text,
                    )
                    _persist_new_chat_session(current_sid)
                    st.rerun()
                    return

                # Preserve exactly what the learner typed in the visible chat;
                # use the resolved subject only for generation.
                st.session_state.chat["topic"] = semantic_topic_text
                st.session_state.chat_study_mode_established = True
                st.session_state.chat_root_topic = semantic_topic_text
                data["submitted_text"] = _submitted_text() or display_topic_text
                st.session_state.chat["interrogate"] = data

                intro_topic = (
                    display_topic_text
                    if re.search(
                        r"\b(compare|comparison|contrast|difference\s+between|versus|vs\.?)\b",
                        display_topic_text,
                        flags=re.IGNORECASE,
                    )
                    else resolved_learning_topic
                )
                intro_resp = fetch_study_full(
                    intro_topic,
                    mode="intro",
                    profile_context=data.get("topic_profile"),
                )
                intro = intro_resp.get("answer", "").strip()

                st.session_state.chat_intro = intro
                st.session_state.chat["illustrate"] = None
                st.session_state.chat_direct_answer = None
                st.session_state.chat_answers = {}
                st.session_state.chat_followups = {}
                st.session_state.chat_open_questions = set()
                st.session_state.chat_visited_questions = set()

                st.session_state.chat_root_interrogate = {
                **data,
                "ts": now_label(),
                }
                st.session_state.chat_root_illustrate = None
                st.session_state.chat_root_intro = intro
                st.session_state.chat_root_answers = {}
                st.session_state.chat_root_followups = {}
                st.session_state.chat_root_open_questions = set()
                st.session_state.chat_root_visited_questions = set()

                _sync_chat_root_snapshot()
                _persist_new_chat_session(current_sid)

            st.rerun()
        except Exception as e:
            st.error(f"Error calling /interrogate: {e}")

    def _run_new_chat_illustrate(
        topic_text: str,
        show_spinner: bool = True,
    ) -> None:
        if not topic_text.strip():
            return
        capability_boundary = assess_capability(topic_text)
        if capability_boundary:
            _run_new_chat_interrogate(topic_text, show_spinner=False)
            return
        try:
            current_sid = st.session_state.chat_active_id or st.session_state.chat_loaded_sid
            if not _submitted_text():
                _record_chat_query(topic_text, "illustrate")
            current_sid = _persist_new_chat_session(current_sid)

            if current_sid and st.session_state.chat_loaded_sid == current_sid and _session_has_existing_root():
                _run_new_chat_branch_illustrate(
                    topic_text.strip(),
                    show_spinner=show_spinner,
                )
                st.rerun()
                return

            st.session_state.chat_popup_sid = None
            _reset_query_to_page("chat")

            spinner_context = (
                st.spinner("Generating illustrations... please wait.")
                if show_spinner
                else nullcontext()
            )
            with spinner_context:
                data = fetch_illustrate(topic_text.strip())
                st.session_state.chat["topic"] = topic_text.strip()
                st.session_state.chat_root_topic = topic_text.strip()
                if "chat_bottom_topic_input" in st.session_state:
                    del st.session_state["chat_bottom_topic_input"]
                st.session_state.chat["illustrate"] = {
                    **data,
                    "_stream_pending": True,
                    "ts": now_label(),
                }
                st.session_state.chat["interrogate"] = None
                st.session_state.chat_intro = ""
                st.session_state.chat_direct_answer = None
                st.session_state.chat_answers = {}
                st.session_state.chat_followups = {}
                st.session_state.chat_open_questions = set()
                st.session_state.chat_visited_questions = set()

                st.session_state.chat_root_interrogate = None
                st.session_state.chat_root_illustrate = {
                    **data,
                    "_stream_pending": True,
                    "ts": now_label(),
                }
                st.session_state.chat_root_intro = ""
                st.session_state.chat_root_answers = {}
                st.session_state.chat_root_followups = {}
                st.session_state.chat_root_open_questions = set()
                st.session_state.chat_root_visited_questions = set()

                _persist_new_chat_session(current_sid)
            st.rerun()
        except Exception as e:
            st.error(f"Error calling /illustrate: {e}")

    def _looks_like_casual_generation(prompt: str) -> bool:
        if _is_positive_acknowledgement(prompt):
            return True
        raw_prompt = (prompt or "").lower().replace("’", "'").replace("'", "")
        normalized = re.sub(r"[^a-z0-9 ]+", " ", raw_prompt)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        casual_patterns = (
            r"^(hi|hello|hey|hiya|yo|sup|good morning|good afternoon|good evening)\b",
            r"^(how are you|how you doing|how are things|how are things going)\b",
            r"^(hows|how is) (it|life|everything)\b",
            r"^(so )?(whats|what is) (up|going on)\b",
            r"^what are you (doing|up to)\b",
            r"^(thanks|thank you|bye|goodbye|see you)\b",
            r"^(i am|im|my name is|you can call me|call me)\s+[a-z][a-z0-9 -]{0,39}$",
            r"^(cool|nice|awesome|wonderful|perfect|great|all good)$",
            r"^(rest for today|lets rest for today|let us rest for today|done for today|thats all for today|that is all for today|call it a day)$",
            r"^(who are you|what can you do|how can you help)\b",
            r"^(it is |its )?(so |too |very |really |quite |pretty )?(hot|cold|warm|chilly|humid|windy|rainy|uncomfortable)( today| tonight| outside| here)?$",
        )
        return any(re.match(pattern, normalized) for pattern in casual_patterns)

    def _is_explicit_qm_prompt(prompt: str) -> bool:
        normalized = (prompt or "").strip()
        if re.search(
            r"\b(?:not|no|don['\u2019]?t|do not|without)\b"
            r".{0,64}\b(?:question\s*map|qmap|qm)\b",
            normalized,
            flags=re.IGNORECASE,
        ):
            return False
        return bool(
            is_explicit_knowledge_structure_request(normalized)
            or
            re.search(
                r"\b(question\s*map|qmap|qm)\b|\b(generate|create|build|make)\b.*\bmap\b",
                normalized,
                flags=re.IGNORECASE,
            )
        )

    def _queue_new_chat_request(
        topic_text: str,
        action: str,
        *,
        request_kind: str = "",
        semantic_topic: str = "",
        knowledge_structure_data: Optional[Dict[str, Any]] = None,
        offer_subject_choice: bool = True,
        learning_trail_action: Optional[Dict[str, Any]] = None,
    ) -> bool:
        prompt = (topic_text or "").strip()
        action = (action or "interrogate").strip().lower()
        if action not in {"interrogate", "illustrate"}:
            action = "interrogate"

        if (
            not prompt
            or st.session_state._nc_pending_request
            or st.session_state._nc_generating
            or st.session_state.get("qc_pending_request")
        ):
            return False

        if local_tools and not request_kind and offer_subject_choice:
            local_tools.record_request(prompt, action)

        # Bare recognised fields get a choice, never an inferred curriculum.
        subject = ""
        if offer_subject_choice and action == "interrogate" and not request_kind:
            def assess_field(name):
                response = requests.post(
                    st.session_state.api_base.rstrip("/") + "/qc/assess",
                    json={"topic": name}, timeout=(2, 8),
                )
                response.raise_for_status()
                return response.json()
            subject = recognised_subject(prompt, assess_field)
        if offer_subject_choice and subject:
            _save_chat_choices(prompt, action, f"How would you like to explore {subject}?", [
                dict(action="overview", title="Quick overview", icon="explore", query=prompt,
                     description="The key ideas, with a clear starting point."),
                dict(action="study", title="Study as a subject", icon="route",
                     query=f"Teach me {subject} as a subject",
                     description="A structured learning path, guided by questions."),
            ])

        st.session_state.pop("_ini_subject_choice", None)

        # The active subject view shares this composer with ordinary New Chat.
        # Keep its curriculum in history while allowing the next message to run.
        if st.session_state.get("qc_active_id"):
            st.session_state.qc_active_id = None
            st.session_state.qc_state = None

        # Product facts are deterministic local responses. Sending them
        # through the asynchronous-looking generation lifecycle only creates
        # avoidable latency and can leave a stale Thinking placeholder if a
        # hosted rerun interrupts the transition.
        quick_profile = _refresh_chat_user_profile(prompt)
        if not request_kind and action == "interrogate" and (
            abbreviation_clarification(prompt)
            or _local_conversation_answer(prompt, quick_profile)
            or answer_ini_product_query(prompt)
        ):
            st.session_state._nc_bottom_composer_revision += 1
            st.session_state.chat_top_enter_submit = False
            st.session_state.chat_bottom_enter_submit = False
            st.session_state.nc_started = True
            _run_new_chat_interrogate(prompt, show_spinner=False)
            return True

        pending_qm_choice = st.session_state.get("chat_pending_qm_confirmation")
        normalized_choice = re.sub(r"[^a-z0-9 ]+", " ", prompt.lower()).strip()
        pending_discussion_choice = st.session_state.get("chat_pending_discussion_action")
        hide_internal_qm_action = bool(
            isinstance(pending_discussion_choice, dict)
            and re.match(
                r"^(generate|question map|create|build|make)\b",
                normalized_choice,
            )
        )
        active_discussion_state = st.session_state.get("chat_active_discussion")
        discussion_interaction = bool(
            isinstance(active_discussion_state, dict)
            and (
                re.fullmatch(r"[1-3]", normalized_choice)
                or normalized_choice in {
                    "explain more",
                    "previous question",
                    "previous answer",
                    "next question",
                    "next question set",
                }
                or isinstance(active_discussion_state.get("awaiting_option_index"), int)
            )
        )
        interpreting_topic_shift = bool(
            _latest_response_mode() == "conversation"
            and not isinstance(pending_qm_choice, dict)
            and not _is_explicit_qm_prompt(prompt)
            and not _looks_like_casual_generation(prompt)
        )

        st.session_state._nc_pending_request = {
            "submitted_text": submitted_text,
            "prompt": prompt,
            "action": action,
            "ts": now_label(),
            # Every request begins in interpretation. The generation phase is
            # selected only after this first state has been visibly rendered.
            "status_mode": "thinking",
            "hide_user_bubble": hide_internal_qm_action,
            "request_kind": request_kind,
            "semantic_topic": semantic_topic,
            "knowledge_structure_data": knowledge_structure_data,
            "learning_trail_action": learning_trail_action,
        }
        st.session_state._nc_bottom_composer_revision += 1
        st.session_state.chat_top_enter_submit = False
        st.session_state.chat_bottom_enter_submit = False
        st.session_state.nc_started = True
        st.rerun()
        return True

    def _advance_new_chat_composer() -> None:
        """Clear the shared composer as soon as an accepted request is queued."""
        st.session_state._nc_bottom_composer_revision += 1
        st.session_state.chat_top_enter_submit = False
        st.session_state.chat_bottom_enter_submit = False

    def _render_new_chat_generation_placeholder(
        action: str = "interrogate",
        status_mode: str = "generating",
    ) -> None:
        generation_icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
        generation_icon_data = base64.b64encode(
            generation_icon_path.read_bytes()
        ).decode("ascii")
        if action == "illustrate":
            status_copy = "Creating illustration..."
        else:
            status_copy = {
                "subject_learning": "Building your subject learning path...",
                "thinking": "Thinking...",
                "forming": "Forming your answer...",
                "question_map": "Generating Question Map...",
            }.get(status_mode, "Generating response... may take some time.")
        progress_light_labels = {
            "subject_learning": "Subject learning path is being built",
            "forming": "Answer is forming",
            "question_map": "Question Map is being generated",
        }
        progress_light_label = progress_light_labels.get(status_mode)
        forming_lines = "" if not progress_light_label else f"""
              <div class="nc-answer-forming-lines" aria-label="{progress_light_label}">
                <span class="nc-answer-forming-line"></span>
                <span class="nc-answer-forming-line"></span>
                <span class="nc-answer-forming-line"></span>
              </div>
        """
        st.markdown(
            f"""
            <style>
            .nc-generation-placeholder {{
                transform: translateY(18px) !important;
            }}

            .nc-generation-placeholder .nc-generation-copy {{
                display: flex;
                align-items: center;
                gap: 9px;
                margin: 0;
                color: #4b5565;
                font-size: 17px;
                font-weight: 520;
                letter-spacing: -0.01em;
                line-height: 1.4;
            }}

            .nc-generation-placeholder img.nc-generation-icon {{
                width: 15px !important;
                height: 25px !important;
                max-width: 15px !important;
                max-height: 25px !important;
                display: block;
                flex: 0 0 auto;
                object-fit: contain;
                filter: drop-shadow(0 3px 7px rgba(245, 27, 63, 0.18));
                animation: nc-generation-icon-think 1.18s ease-in-out infinite;
            }}

            .nc-generation-placeholder .nc-answer-forming-lines {{
                width: min(620px, calc(100vw - 390px));
                min-width: 260px;
                margin: 13px 0 0 24px;
                display: grid;
                gap: 8px;
            }}

            .nc-generation-placeholder .nc-answer-forming-line {{
                height: 7px;
                border-radius: 999px;
                background: linear-gradient(
                    90deg,
                    rgba(203, 210, 221, 0.30) 0%,
                    rgba(244, 63, 94, 0.16) 42%,
                    rgba(203, 210, 221, 0.30) 74%
                );
                background-size: 220% 100%;
                animation: nc-answer-forming 1.45s ease-in-out infinite;
            }}

            .nc-generation-placeholder .nc-answer-forming-line:nth-child(2) {{
                width: 88%;
                animation-delay: 0.16s;
            }}

            .nc-generation-placeholder .nc-answer-forming-line:nth-child(3) {{
                width: 67%;
                animation-delay: 0.32s;
            }}

            @keyframes nc-answer-forming {{
                0% {{ background-position: 100% 0; opacity: 0.48; }}
                50% {{ opacity: 1; }}
                100% {{ background-position: -120% 0; opacity: 0.48; }}
            }}

            @keyframes nc-generation-icon-think {{
                0%, 100% {{ opacity: 0.30; transform: scale(0.94); }}
                46% {{ opacity: 1; transform: scale(1.025); }}
                62% {{ opacity: 0.72; transform: scale(1); }}
            }}

            @media (max-width: 760px) {{
                .nc-generation-placeholder .nc-answer-forming-lines {{
                    width: calc(100vw - 76px);
                    min-width: 0;
                }}
            }}
            </style>
            <div class="nc-generation-placeholder">
              <div class="nc-generation-copy">
                <img class="nc-generation-icon" src="data:image/png;base64,{generation_icon_data}" alt="">
                <span>{status_copy}</span>
              </div>
              {forming_lines}
            </div>
            """,
            unsafe_allow_html=True,
        )

    def _generate_pending_new_chat_response(generation_slot: Any) -> None:
        pending = st.session_state._nc_pending_request
        if not isinstance(pending, dict):
            return

        if st.session_state._nc_generating:
            started_at = float(
                st.session_state.get("_nc_generating_started_at") or 0.0
            )
            # A live run for this session executes serially. If a later rerun
            # sees this lock, the earlier run was interrupted and cannot clear
            # it. Recover immediately instead of displaying Thinking forever.
            if not started_at or (time.time() - started_at) >= 2.0:
                st.session_state._nc_generating = False
                st.session_state._nc_generating_started_at = 0.0
            else:
                return

        prompt = (pending.get("prompt") or "").strip()
        action = (pending.get("action") or "interrogate").strip().lower()
        request_kind = (pending.get("request_kind") or "").strip().lower()
        semantic_topic = (pending.get("semantic_topic") or "").strip()
        knowledge_structure_data = pending.get("knowledge_structure_data")
        learning_trail_action = pending.get("learning_trail_action")
        if isinstance(learning_trail_action, dict) and (
            learning_trail_action.get("owner") != st.session_state.visitor_id
            or learning_trail_action.get("chat") != st.session_state.chat_active_id
        ):
            st.session_state._nc_pending_request = None
            return
        status_mode = (pending.get("status_mode") or "generating").strip().lower()
        if not prompt:
            st.session_state._nc_pending_request = None
            return

        st.session_state._nc_generating = True
        st.session_state._nc_generating_started_at = time.time()
        try:
            with generation_slot.container():
                _render_new_chat_generation_placeholder(action, "thinking")

            # Give the interpretation state enough time to be perceived, then
            # reveal the operation InI has selected. Clarification stays in the
            # Thinking state because no answer/map generation has begun.
            # Let the interpretation phase register as a deliberate act of
            # judgment before revealing the operation InI selected.
            # Keep the decision phase visible long enough to feel intentional,
            # even after Streamlit's rerun/render latency is accounted for.
            time.sleep(8.0)
            confirmed_question_map = bool(
                isinstance(
                    st.session_state.get("chat_pending_qm_confirmation"),
                    dict,
                )
                and re.match(
                    r"^(yes|yeah|yep|sure|okay|ok|please|go ahead|do it|generate)\b",
                    re.sub(r"[^a-z0-9 ]+", " ", prompt.lower()).strip(),
                )
            )
            resolved_status = resolve_generation_status(
                action,
                request_kind=request_kind,
                explicit_question_map=_is_explicit_qm_prompt(prompt),
                confirmed_question_map=confirmed_question_map,
            )

            if resolved_status != "thinking":
                generation_slot.empty()
                with generation_slot.container():
                    _render_new_chat_generation_placeholder(action, resolved_status)

            if action == "illustrate":
                st.iframe(
                    """
                    <script>
                    (() => {
                      try {
                        const doc = window.parent.document;
                        doc.getElementById(
                          'ini-illustrate-stream-handoff'
                        )?.remove();

                        const source = doc.querySelector(
                          '.nc-generation-placeholder'
                        );
                        if (!source) return;

                        const rect = source.getBoundingClientRect();
                        const clone = source.cloneNode(true);
                        clone.id = 'ini-illustrate-stream-handoff';
                        clone.dataset.baselineVisibleExampleCount = String(
                          (
                            doc.body.innerText.match(
                              /Example\\s*1\\b/gi
                            ) || []
                          ).length
                        );
                        Object.assign(clone.style, {
                          position: 'fixed',
                          left: `${rect.left}px`,
                          top: `${rect.top}px`,
                          width: `${rect.width}px`,
                          minHeight: `${rect.height}px`,
                          zIndex: '2147482000',
                          pointerEvents: 'none',
                          marginTop: '0',
                          visibility: 'hidden'
                        });
                        clone.style.setProperty(
                          'transform',
                          'none',
                          'important'
                        );
                        doc.body.appendChild(clone);

                        const positionInResponseLane = () => {
                          const queries = doc.querySelectorAll(
                            '.nc-user-bubble'
                          );
                          const query = queries[queries.length - 1];
                          if (!query) return;

                          const queryRect = query.getBoundingClientRect();
                          const desiredTop = queryRect.bottom + 18;
                          const maximumTop = Math.max(
                            18,
                            window.parent.innerHeight - rect.height - 24
                          );
                          clone.style.left = `${rect.left}px`;
                          clone.style.top = `${
                            Math.max(18, Math.min(desiredTop, maximumTop))
                          }px`;
                        };

                        const revealAfterOriginalLeaves = () => {
                          if (!clone.isConnected) return;
                          if (!source.isConnected) {
                            positionInResponseLane();
                            clone.style.visibility = 'visible';
                          }
                          requestAnimationFrame(revealAfterOriginalLeaves);
                        };
                        requestAnimationFrame(revealAfterOriginalLeaves);

                        setTimeout(() => clone.remove(), 120000);
                      } catch (err) {}
                    })();
                    </script>
                    """,
                    height=1,
                    tab_index=-1,
                )

            with generation_slot.container():
                if action == "illustrate":
                    _run_new_chat_illustrate(prompt, show_spinner=False)
                else:
                    _run_new_chat_interrogate(
                        prompt,
                        show_spinner=False,
                        forced_knowledge_structure_topic=(
                            semantic_topic
                            if request_kind == "knowledge_structure"
                            else ""
                        ),
                        forced_knowledge_structure_data=(
                            knowledge_structure_data
                            if request_kind == "knowledge_structure"
                            else None
                        ),
                        learning_trail_action=learning_trail_action,
                    )
        finally:
            # Clear the loading UI before a rerun starts painting the answer.
            # Streamlit otherwise keeps this previous-run container visible
            # until the new run reaches its old position (after the answer).
            generation_slot.empty()
            st.session_state._nc_pending_request = None
            st.session_state._nc_generating = False
            st.session_state._nc_generating_started_at = 0.0

        st.rerun()

    def _render_pending_new_chat_continuation(pending: Dict[str, Any]) -> None:
        pending_prompt = (pending.get("submitted_text") or pending.get("prompt") or "").strip()
        pending_ts = (pending.get("ts") or "").strip()
        if not pending_prompt:
            return

        st.markdown('<div class="nc-pending-inline-anchor"></div>', unsafe_allow_html=True)
        if not pending.get("hide_user_bubble"):
            _render_nc_user_bubble(
                pending_prompt,
                pending_ts,
                extra_class="nc-pending-inline-query",
                query_mode=(pending.get("action") or "").strip().lower(),
            )

        generation_slot = st.empty()
        with generation_slot.container():
            _render_new_chat_generation_placeholder(
                (pending.get("action") or "interrogate").strip().lower(),
                (pending.get("status_mode") or "generating").strip().lower(),
            )

        _render_new_chat_bottom_uib()

        st.iframe(
            """
            <script>
            requestAnimationFrame(() => {
              try {
                const doc = window.parent.document;
                const anchor = doc.querySelector('.nc-pending-inline-anchor');
                if (anchor) {
                  anchor.scrollIntoView({ block: 'center', behavior: 'smooth' });
                }
              } catch (err) {}
            });
            </script>
            """,
            height=1,
            tab_index=-1,
        )

        _generate_pending_new_chat_response(generation_slot)

    def _render_pending_qc_continuation(pending: Dict[str, Any]) -> None:
        """Append QC's loading turn without replacing the existing chat timeline."""
        pending_prompt = (pending.get("prompt") or "").strip()
        if not pending_prompt:
            return

        st.markdown('<div class="nc-pending-inline-anchor"></div>', unsafe_allow_html=True)
        _render_nc_user_bubble(
            pending_prompt,
            (pending.get("ts") or now_label()).strip(),
            extra_class="nc-pending-inline-query",
            query_mode="interrogate",
        )
        generation_slot = st.empty()
        with generation_slot.container():
            _render_new_chat_generation_placeholder(
                "interrogate",
                "subject_learning" if pending.get("phase") == "building" else "thinking",
            )

        _render_new_chat_bottom_uib()
        focus_qc_query(str(pending.get("ts") or pending_prompt))

        qc_processed = qc_ui.process_pending_qc(
            st.session_state.visitor_id,
            st.session_state.api_base,
            _attach_curriculum_to_new_chat,
        )
        generation_slot.empty()
        if not qc_processed:
            _queue_new_chat_request(pending_prompt, "interrogate")

    def _render_nc_latest_scroll_target() -> None:
        st.markdown(
            '<div id="nc-latest-response" class="nc-latest-response-anchor"></div>',
            unsafe_allow_html=True,
        )

    def _render_nc_scroll_to_latest_once() -> None:
        if not st.session_state._nc_scroll_to_latest_response:
            return

        st.iframe(
            """
            <script>
            requestAnimationFrame(() => {
              try {
                const doc = window.parent.document;
                const win = doc.defaultView || window.parent;
                const anchor = doc.querySelector('#nc-latest-response');
                if (anchor) {
                  const top = anchor.getBoundingClientRect().top + win.scrollY - 82;
                  win.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
                  const scrollers = [
                    doc.scrollingElement,
                    doc.documentElement,
                    doc.body,
                    doc.querySelector('[data-testid="stAppViewContainer"]'),
                    doc.querySelector('[data-testid="stMain"]'),
                    doc.querySelector('.main')
                  ].filter(Boolean);
                  for (const scroller of scrollers) {
                    if (scroller.scrollHeight > scroller.clientHeight + 20) {
                      const boxTop = anchor.getBoundingClientRect().top
                        - scroller.getBoundingClientRect().top
                        + scroller.scrollTop
                        - 82;
                      scroller.scrollTo({ top: Math.max(0, boxTop), behavior: 'smooth' });
                    }
                  }
                }
              } catch (err) {}
            });
            </script>
            """,
            height=1,
            tab_index=-1,
        )
        st.session_state._nc_scroll_to_latest_response = False

    def _render_nc_scroll_controls() -> None:
        st.iframe(
            """
            <script>
            (() => {
              try {
                const doc = window.parent.document;
                const win = doc.defaultView || window.parent;
                const old = doc.getElementById('ini-nc-scroll-controls');
                if (old) old.remove();

                const styleId = 'ini-nc-scroll-controls-style';
                if (!doc.getElementById(styleId)) {
                  const style = doc.createElement('style');
                  style.id = styleId;
                  style.textContent = `
                    #ini-nc-scroll-controls {
                      position: fixed;
                      z-index: 2147483000;
                      right: 22px;
                      top: 50%;
                      transform: translateY(-50%);
                      display: flex;
                      flex-direction: column;
                      gap: 8px;
                      pointer-events: auto;
                    }
                    #ini-nc-scroll-controls button {
                      width: 38px;
                      height: 38px;
                      border: 1px solid rgba(15, 23, 42, 0.12);
                      border-radius: 13px;
                      color: #0f172a;
                      background: rgba(255, 255, 255, 0.94);
                      box-shadow: 0 8px 22px rgba(15, 23, 42, 0.11);
                      font: 800 17px/1 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
                      cursor: pointer;
                      transition: transform 120ms ease, border-color 120ms ease, color 120ms ease;
                    }
                    #ini-nc-scroll-controls button:hover {
                      transform: translateY(-1px);
                      border-color: rgba(245, 27, 63, 0.45);
                      color: #f51b3f;
                    }
                    #ini-nc-scroll-controls button[title="Your queries"] {
                      border-color: #f51b3f;
                      background: rgba(255, 255, 255, 0.94);
                      color: #f51b3f;
                    }
                    #ini-nc-scroll-controls button[title="Your queries"]:hover {
                      border-color: #d91435;
                      background: #ffffff;
                      color: #d91435;
                    }
                    #ini-nc-query-navigator {
                      position: fixed;
                      inset: 0;
                      z-index: 2147483001;
                      display: grid;
                      place-items: center;
                      padding: 22px;
                      background: rgba(15, 23, 42, 0.24);
                      backdrop-filter: blur(4px);
                    }
                    #ini-nc-query-navigator__panel {
                      width: min(500px, 100%);
                      max-height: min(680px, calc(100vh - 44px));
                      overflow: auto;
                      padding: 20px;
                      border: 1px solid #e7eaf0;
                      border-radius: 20px;
                      background: #ffffff;
                      box-shadow: 0 24px 60px rgba(15, 23, 42, 0.2);
                    }
                    .ini-nc-query-navigator__header {
                      display: flex;
                      align-items: center;
                      justify-content: space-between;
                      gap: 16px;
                      margin-bottom: 5px;
                    }
                    .ini-nc-query-navigator__title {
                      margin: 0;
                      color: #111827;
                      font: 700 18px/1.3 "Aptos", "Segoe UI", sans-serif;
                    }
                    .ini-nc-query-navigator__caption {
                      margin: 0 0 16px;
                      color: #6b7280;
                      font: 400 13px/1.45 "Aptos", "Segoe UI", sans-serif;
                    }
                    .ini-nc-query-navigator__close {
                      width: 32px;
                      height: 32px;
                      border: 1px solid #e5e7eb;
                      border-radius: 10px;
                      background: #ffffff;
                      color: #4b5563;
                      font: 600 18px/1 "Aptos", "Segoe UI", sans-serif;
                      cursor: pointer;
                    }
                    .ini-nc-query-navigator__item {
                      display: flex;
                      align-items: center;
                      gap: 10px;
                      width: 100%;
                      margin: 0;
                      padding: 12px 4px;
                      border: 0;
                      border-bottom: 1px solid #edf0f4;
                      border-radius: 10px;
                      background: transparent;
                      color: #374151;
                      text-align: left;
                      font: 400 14px/1.45 "Aptos", "Segoe UI", sans-serif;
                      cursor: pointer;
                      transition: background 120ms ease, padding 120ms ease;
                    }
                    .ini-nc-query-navigator__item:hover {
                      padding-left: 10px;
                      padding-right: 10px;
                      background: #f7f8fa;
                    }
                    .ini-nc-query-navigator__number {
                      display: grid;
                      flex: 0 0 auto;
                      place-items: center;
                      width: 22px;
                      height: 22px;
                      border-radius: 999px;
                      background: #fff1f3;
                      color: #f51b3f;
                      font: 700 12px/1 "Aptos", "Segoe UI", sans-serif;
                    }
                    .ini-nc-query-navigator__label {
                      flex: 1 1 auto;
                      min-width: 0;
                      overflow: hidden;
                      text-overflow: ellipsis;
                      white-space: nowrap;
                    }
                    .ini-nc-query-navigator__arrow {
                      flex: 0 0 auto;
                      color: #9ca3af;
                      font: 500 17px/1 "Aptos", "Segoe UI", sans-serif;
                    }
                    @media (max-width: 760px) {
                      #ini-nc-scroll-controls {
                        right: max(7px, env(safe-area-inset-right));
                        top: 50%;
                        bottom: auto;
                        display: flex;
                        gap: 6px;
                        transform: translateY(-50%);
                      }
                      #ini-nc-scroll-controls button {
                        width: 34px;
                        height: 34px;
                        border-radius: 11px;
                        font-size: 15px;
                        box-shadow: 0 6px 16px rgba(15, 23, 42, 0.10);
                      }
                      #ini-nc-query-navigator {
                        padding:
                          max(12px, env(safe-area-inset-top))
                          max(12px, env(safe-area-inset-right))
                          max(12px, env(safe-area-inset-bottom))
                          max(12px, env(safe-area-inset-left));
                      }
                      #ini-nc-query-navigator__panel {
                        width: 100%;
                        max-height: calc(100dvh - 24px);
                        padding: 16px;
                        border-radius: 16px;
                      }
                      .ini-nc-query-navigator__label {
                        overflow: visible;
                        text-overflow: clip;
                        white-space: normal;
                      }
                    }
                  `;
                  doc.head.appendChild(style);
                }

                const scrollables = () => [
                  doc.scrollingElement,
                  doc.documentElement,
                  doc.body,
                  doc.querySelector('[data-testid="stAppViewContainer"]'),
                  doc.querySelector('[data-testid="stMain"]'),
                  doc.querySelector('.main')
                ].filter(Boolean).filter((el, index, arr) => arr.indexOf(el) === index);

                const applyScroll = (kind) => {
                  const isMobile = win.matchMedia('(max-width: 760px)').matches;
                  if (isMobile) {
                    const candidates = scrollables()
                      .map((el) => ({
                        el,
                        range: Math.max(0, el.scrollHeight - el.clientHeight)
                      }))
                      .filter(({ range }) => range > 8)
                      .sort((a, b) => b.range - a.range);
                    const target = candidates.find(({ el }) =>
                      el.matches?.('[data-testid="stMain"], [data-testid="stAppViewContainer"], .main')
                    )?.el || candidates[0]?.el;
                    if (!target) return;

                    const viewportHeight = target.clientHeight || win.innerHeight;
                    const currentTop = target.scrollTop || 0;
                    const maxTop = Math.max(0, target.scrollHeight - viewportHeight);
                    let nextTop = currentTop;
                    if (kind === 'home') nextTop = 0;
                    else if (kind === 'end') nextTop = maxTop;
                    else if (kind === 'up') nextTop = Math.max(0, currentTop - (viewportHeight * 0.72));
                    else if (kind === 'down') nextTop = Math.min(maxTop, currentTop + (viewportHeight * 0.72));
                    target.scrollTo({ top: nextTop, behavior: 'smooth' });
                    if (kind === 'end') {
                      const settleAtEnd = () => target.scrollTo({
                        top: Math.max(0, target.scrollHeight - target.clientHeight),
                        behavior: 'auto'
                      });
                      win.requestAnimationFrame(() => win.requestAnimationFrame(settleAtEnd));
                      win.setTimeout(settleAtEnd, 240);
                    }
                    return;
                  }

                  const amount = win.innerHeight * 0.82;
                  for (const el of scrollables()) {
                    if (kind === 'home') {
                      if (el === doc.scrollingElement || el === doc.documentElement || el === doc.body) {
                        win.scrollTo({ top: 0, behavior: 'smooth' });
                      }
                      el.scrollTo?.({ top: 0, behavior: 'smooth' });
                    } else if (kind === 'end') {
                      const bottom = Math.max(0, el.scrollHeight - el.clientHeight);
                      if (el === doc.scrollingElement || el === doc.documentElement || el === doc.body) {
                        win.scrollTo({ top: doc.documentElement.scrollHeight, behavior: 'smooth' });
                      }
                      el.scrollTo?.({ top: bottom, behavior: 'smooth' });
                    } else if (kind === 'up') {
                      if (el === doc.scrollingElement || el === doc.documentElement || el === doc.body) {
                        win.scrollBy({ top: -amount, behavior: 'smooth' });
                      }
                      el.scrollBy?.({ top: -amount, behavior: 'smooth' });
                    } else if (kind === 'down') {
                      if (el === doc.scrollingElement || el === doc.documentElement || el === doc.body) {
                        win.scrollBy({ top: amount, behavior: 'smooth' });
                      }
                      el.scrollBy?.({ top: amount, behavior: 'smooth' });
                    }
                  }
                };

                const openQueryNavigator = () => {
                  doc.getElementById('ini-nc-query-navigator')?.remove();
                  const queries = [...doc.querySelectorAll('.nc-user-bubble')]
                    .map((bubble) => ({
                      bubble,
                      text: bubble.querySelector('.nc-user-bubble__prompt')?.innerText?.trim() || ''
                    }))
                    .filter(({ text }) => text);

                  const overlay = doc.createElement('div');
                  overlay.id = 'ini-nc-query-navigator';
                  const panel = doc.createElement('section');
                  panel.id = 'ini-nc-query-navigator__panel';
                  panel.setAttribute('role', 'dialog');
                  panel.setAttribute('aria-modal', 'true');
                  panel.setAttribute('aria-label', 'Your queries');

                  const header = doc.createElement('div');
                  header.className = 'ini-nc-query-navigator__header';
                  const title = doc.createElement('h2');
                  title.className = 'ini-nc-query-navigator__title';
                  title.textContent = 'Your queries';
                  const close = doc.createElement('button');
                  close.className = 'ini-nc-query-navigator__close';
                  close.type = 'button';
                  close.setAttribute('aria-label', 'Close query list');
                  close.textContent = '×';
                  header.append(title, close);
                  panel.append(header);

                  const caption = doc.createElement('p');
                  caption.className = 'ini-nc-query-navigator__caption';
                  caption.textContent = queries.length
                    ? 'Choose a query to jump directly to it.'
                    : 'Your queries will appear here as the conversation grows.';
                  panel.append(caption);

                  queries.forEach(({ bubble, text }, index) => {
                    const item = doc.createElement('button');
                    item.className = 'ini-nc-query-navigator__item';
                    item.type = 'button';
                    const number = doc.createElement('span');
                    number.className = 'ini-nc-query-navigator__number';
                    number.textContent = String(index + 1);
                    const label = doc.createElement('span');
                    label.className = 'ini-nc-query-navigator__label';
                    label.textContent = text;
                    const arrow = doc.createElement('span');
                    arrow.className = 'ini-nc-query-navigator__arrow';
                    arrow.textContent = '→';
                    item.append(number, label, arrow);
                    item.addEventListener('click', () => {
                      overlay.remove();
                      bubble.scrollIntoView({ behavior: 'smooth', block: 'start' });
                    });
                    panel.append(item);
                  });

                  const dismiss = () => overlay.remove();
                  close.addEventListener('click', dismiss);
                  overlay.addEventListener('click', (event) => {
                    if (event.target === overlay) dismiss();
                  });
                  overlay.append(panel);
                  doc.body.append(overlay);
                };

                const wrap = doc.createElement('div');
                wrap.id = 'ini-nc-scroll-controls';
                const actions = [
                  ['Home', '↑', () => applyScroll('home')],
                  ['Page up', '⇞', () => applyScroll('up')],
                  ['Page down', '⇟', () => applyScroll('down')],
                  ['End', '↓', () => applyScroll('end')],
                ];
                actions.push(['Your queries', 'Q', openQueryNavigator]);
                /*LOCAL_ACTION*/
                for (const [title, label, action, icon] of actions) {
                  const btn = doc.createElement('button');
                  btn.type = 'button';
                  btn.title = title;
                  btn.setAttribute('aria-label', title);
                  btn.textContent = label;
                  if (icon) {
                    const mark = doc.createElement('span');
                    mark.setAttribute('aria-hidden', 'true');
                    mark.style.cssText = 'display:block;margin:auto;width:100%;height:76%;';
                    mark.style.background = 'url("' + icon + '") center / contain no-repeat';
                    btn.appendChild(mark);
                  }
                  btn.addEventListener('click', action);
                  wrap.appendChild(btn);
                }
                doc.body.appendChild(wrap);
              } catch (err) {}
            })();
            </script>
            """.replace("/*LOCAL_ACTION*/", local_tools.scroll_action(splash_icon_data) if local_tools else ""),
            height=1,
            tab_index=-1,
        )

    def _render_new_chat_top_uib() -> tuple:
        if st.session_state.chat_top_topic_input == "" and st.session_state.chat.get("topic"):
            st.session_state.chat_top_topic_input = st.session_state.chat.get("topic", "")

        icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
        icon_data = base64.b64encode(icon_path.read_bytes()).decode("ascii")
        st.markdown(
            f"""
            <style>
            [data-testid="stMainBlockContainer"]:has(.nc-landing-marker) {{
                width: 100%;
                max-width: none;
                padding-top: 1.2rem;
                padding-bottom: 2rem;
            }}

            [data-testid="stVerticalBlock"]:has(.nc-landing-marker) {{
                min-height: calc(100vh - 70px);
                position: relative;
                isolation: isolate;
                background:
                    radial-gradient(ellipse 72% 58% at 50% 43%,
                        rgba(245, 27, 63, 0.058) 0%,
                        rgba(245, 27, 63, 0.025) 42%,
                        rgba(245, 27, 63, 0) 76%);
            }}

            .nc-landing-marker {{
                display: none;
            }}

            [data-testid="stElementContainer"]:has(.nc-landing-brand) {{
                width: min(100%, 900px);
                margin: 0 auto;
            }}

            .nc-landing-brand {{
                width: 100%;
                display: grid;
                grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
                align-items: center;
            }}

            .nc-landing-brand-left {{
                display: flex;
                align-items: center;
                justify-self: end;
                gap: 8px;
            }}

            .nc-landing-brand img {{
                width: 70px;
                height: 70px;
                object-fit: contain;
                flex: 0 0 70px;
                margin-right: -14px;
                transform: translateX(10px);
            }}

            .nc-landing-wordmark {{
                color: #0f172a;
                font-size: 43px;
                font-weight: 800;
                line-height: 1;
            }}

            .nc-landing-wordmark-accent {{
                grid-column: 3;
                justify-self: start;
                color: #f51b3f;
            }}

            .nc-landing-wordmark-dot {{
                grid-column: 2;
                justify-self: center;
            }}

            .nc-landing-heading {{
                width: min(calc(100% - 32px), 860px);
                margin: 18px auto 0;
                transform: none;
                color: #111827;
                font-size: clamp(58px, calc(5.2vw + 2px), 78px);
                font-weight: 610;
                line-height: 1.12;
                letter-spacing: 0.012em;
                text-align: center;
                overflow-wrap: normal;
                text-wrap: balance;
                white-space: normal !important;
            }}

            /* Size the landing copy from its real content lane, not the full
               browser viewport. This keeps it inside the space left beside
               the desktop sidebar and also inside narrow mobile screens. */
            [data-testid="stElementContainer"]:has(.nc-landing-heading),
            [data-testid="stElementContainer"]:has(.nc-landing-subtitle) {{
                container-type: inline-size;
            }}

            .nc-landing-greeting {{
                margin: 20px auto 0;
                color: #4b5563;
                font-size: 16px;
                font-weight: 600;
                line-height: 1.35;
                text-align: center;
            }}

            .nc-landing-subtitle {{
                position: relative;
                width: min(calc(100% - 24px), 1120px);
                height: 1.4em;
                margin: 18px auto 30px;
                color: #171717;
                font-size: 23px;
                font-weight: 430;
                line-height: 1.4;
                letter-spacing: 0.006em;
                text-align: center;
                white-space: nowrap;
            }}

            .nc-landing-subtitle__line {{
                position: absolute;
                top: 0;
                left: 50%;
                width: max-content;
                max-width: none;
                overflow: hidden;
                opacity: 0;
                transform: translateX(-50%);
                clip-path: inset(0 100% 0 0);
                white-space: nowrap;
                animation-duration: 28s;
                animation-timing-function: steps(var(--chars), end);
                animation-iteration-count: infinite;
            }}

            .nc-landing-subtitle__line:nth-child(1) {{ animation-name: nc-subtitle-stream-1; }}
            .nc-landing-subtitle__line:nth-child(2) {{ animation-name: nc-subtitle-stream-2; }}
            .nc-landing-subtitle__line:nth-child(3) {{ animation-name: nc-subtitle-stream-3; }}
            .nc-landing-subtitle__line:nth-child(4) {{ animation-name: nc-subtitle-stream-4; }}
            .nc-landing-subtitle__line:nth-child(5) {{ animation-name: nc-subtitle-stream-5; }}
            .nc-landing-subtitle__line:nth-child(6) {{ animation-name: nc-subtitle-stream-6; }}
            .nc-landing-subtitle__line:nth-child(7) {{ animation-name: nc-subtitle-stream-7; }}

            .nc-landing-subtitle__segment {{ display: inline; }}
            .nc-landing-subtitle__mobile-break {{ display: none; }}

            @keyframes nc-subtitle-stream-1 {{
                0% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                5%, 14.27% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                14.28%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-2 {{
                0%, 14.27% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                14.28% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                19.28%, 28.55% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                28.56%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-3 {{
                0%, 28.55% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                28.56% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                33.56%, 42.84% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                42.85%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-4 {{
                0%, 42.84% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                42.85% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                47.85%, 57.12% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                57.13%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-5 {{
                0%, 57.12% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                57.13% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                62.13%, 71.41% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                71.42%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-6 {{
                0%, 71.41% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                71.42% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                76.42%, 85.69% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                85.70%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
            }}
            @keyframes nc-subtitle-stream-7 {{
                0%, 85.69% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                85.70% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                90.70%, 100% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
            }}

            @media (prefers-reduced-motion: reduce) {{
                .nc-landing-subtitle__line {{
                    animation: none;
                    opacity: 0;
                    clip-path: none;
                }}

                .nc-landing-subtitle__line:first-child {{
                    opacity: 1;
                }}
            }}

            .st-key-nc_landing_composer {{
                width: min(100%, 860px);
                margin-inline: auto;
                padding: 8px 10px 10px;
                overflow: hidden;
                border: 1px solid rgba(148, 163, 184, 0.18);
                border-radius: 20px;
                background:
                    linear-gradient(180deg, #ffffff 0%, #fdfefe 100%);
                box-shadow:
                    0 24px 64px rgba(15, 23, 42, 0.08),
                    0 6px 18px rgba(15, 23, 42, 0.035),
                    inset 0 1px 0 rgba(255, 255, 255, 0.98);
                transition: border-color 180ms ease, box-shadow 180ms ease,
                    transform 180ms ease;
            }}

            .st-key-nc_landing_composer:focus-within {{
                border-color: rgba(100, 116, 139, 0.28);
                box-shadow:
                    0 26px 68px rgba(15, 23, 42, 0.095),
                    0 7px 20px rgba(15, 23, 42, 0.04),
                    inset 0 1px 0 rgba(255, 255, 255, 1);
                transform: translateY(-1px);
            }}

            .st-key-nc_landing_composer
            div[data-testid="stTextArea"]:has(textarea[aria-label="NC_TOP_TOPIC"]) {{
                width: min(100%, 860px);
                margin-inline: auto;
                background: transparent !important;
                border: 0 !important;
                box-shadow: none !important;
            }}

            .st-key-nc_landing_composer
            div[data-testid="stTextArea"]:has(textarea[aria-label="NC_TOP_TOPIC"]) > div {{
                overflow: hidden !important;
                padding: 0 !important;
                border: 0 !important;
                border-radius: 14px !important;
                background: transparent !important;
                box-shadow: none !important;
            }}

            .st-key-nc_landing_composer
            div[data-testid="stTextArea"]:has(textarea[aria-label="NC_TOP_TOPIC"]) textarea,
            .st-key-nc_landing_composer
            div[data-testid="stTextArea"]:has(textarea[aria-label="NC_TOP_TOPIC"]) textarea:focus {{
                min-height: 70px !important;
                height: auto !important;
                max-height: 190px !important;
                padding: 18px 18px 12px !important;
                box-sizing: border-box !important;
                resize: none !important;
                overflow-y: auto !important;
                field-sizing: content;
                border: 0 !important;
                border-radius: 14px !important;
                outline: 0 !important;
                color: #111827 !important;
                background: transparent !important;
                box-shadow: none !important;
                font-size: 16px !important;
                line-height: 1.45 !important;
                caret-color: #087f7b;
            }}

            /* The buttons already make submission explicit; Streamlit's
               keyboard-form hint adds noise inside the polished UIB. */
            .st-key-nc_landing_composer [data-testid="InputInstructions"],
            .st-key-nc_landing_composer [data-testid="stInputInstructions"] {{
                display: none !important;
            }}

            .st-key-nc_landing_composer
            div[data-testid="stTextArea"]:has(textarea[aria-label="NC_TOP_TOPIC"])
            textarea::placeholder {{
                color: #8b95a3 !important;
                opacity: 1 !important;
            }}

            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_top_interrogate) {{
                width: min(100%, 370px);
                margin: 18px auto 0;
                gap: 14px;
                flex-wrap: nowrap;
            }}

            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_top_interrogate)
            > div[data-testid="stColumn"] {{
                width: 0 !important;
                min-width: 0 !important;
                flex: 1 1 0 !important;
            }}

            .st-key-nc_top_interrogate div.stButton > button[kind="secondary"],
            .st-key-nc_top_illustrate div.stButton > button[kind="secondary"],
            .st-key-nc_top_interrogate div[data-testid="stFormSubmitButton"] > button,
            .st-key-nc_top_illustrate div[data-testid="stFormSubmitButton"] > button {{
                width: 100% !important;
                min-width: 0 !important;
                height: 42px !important;
                min-height: 42px !important;
                justify-content: center !important;
                padding: 0 18px !important;
                margin: 0 !important;
                border: 1px solid #071126 !important;
                border-radius: 13px !important;
                color: #ffffff !important;
                -webkit-text-fill-color: #ffffff !important;
                background: #071126 !important;
                box-shadow: 0 4px 11px rgba(7, 17, 38, 0.13) !important;
                transition: transform 120ms ease, background 120ms ease,
                    box-shadow 120ms ease;
            }}

            .st-key-nc_top_interrogate div.stButton > button[kind="secondary"]:hover,
            .st-key-nc_top_illustrate div.stButton > button[kind="secondary"]:hover,
            .st-key-nc_top_interrogate div[data-testid="stFormSubmitButton"] > button:hover,
            .st-key-nc_top_illustrate div[data-testid="stFormSubmitButton"] > button:hover {{
                transform: translateY(-1px);
                border-color: #111d35 !important;
                background: #111d35 !important;
                box-shadow: 0 6px 14px rgba(7, 17, 38, 0.17) !important;
            }}

            .st-key-nc_top_interrogate div.stButton > button[kind="secondary"] p,
            .st-key-nc_top_interrogate div.stButton > button[kind="secondary"] span,
            .st-key-nc_top_illustrate div.stButton > button[kind="secondary"] p,
            .st-key-nc_top_illustrate div.stButton > button[kind="secondary"] span,
            .st-key-nc_top_interrogate div[data-testid="stFormSubmitButton"] > button p,
            .st-key-nc_top_interrogate div[data-testid="stFormSubmitButton"] > button span,
            .st-key-nc_top_illustrate div[data-testid="stFormSubmitButton"] > button p,
            .st-key-nc_top_illustrate div[data-testid="stFormSubmitButton"] > button span {{
                color: #ffffff !important;
                -webkit-text-fill-color: #ffffff !important;
                font-size: 14px !important;
                font-weight: 800 !important;
                line-height: 1.4 !important;
                letter-spacing: 0 !important;
                margin: 0 !important;
                white-space: nowrap !important;
            }}

            .st-key-nc_top_interrogate button [data-testid="stMarkdownContainer"],
            .st-key-nc_top_illustrate button [data-testid="stMarkdownContainer"] {{
                overflow: visible !important;
            }}

            [data-testid="stElementContainer"]:has(.nc-explore-label) {{
                width: min(100%, 860px);
                margin: 30px auto 9px;
            }}

            .nc-explore-label {{
                color: #6b7280;
                font-size: 12px;
                font-weight: 700;
                text-transform: uppercase;
            }}

            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai) {{
                width: min(100%, 860px);
                margin-inline: auto;
                display: grid !important;
                grid-template-columns: repeat(4, minmax(0, 1fr));
                gap: 10px;
            }}

            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai)
            > div[data-testid="stColumn"] {{
                width: auto !important;
                min-width: 0 !important;
                flex: none !important;
            }}

            .st-key-nc_explore_ai button,
            .st-key-nc_explore_quantum button,
            .st-key-nc_explore_cognitive button,
            .st-key-nc_explore_kubernetes button {{
                position: relative;
                width: 100% !important;
                min-width: 0 !important;
                height: 42px !important;
                min-height: 42px !important;
                justify-content: center !important;
                gap: 8px;
                padding: 0 12px !important;
                margin: 0 !important;
                overflow: hidden;
                border: 1px solid #dde3e8 !important;
                border-radius: 8px !important;
                color: #34433f !important;
                background: #ffffff !important;
                box-shadow: 0 2px 7px rgba(15, 23, 42, 0.035) !important;
            }}

            .st-key-nc_explore_ai div.stButton > button[kind="secondary"]:hover,
            .st-key-nc_explore_quantum div.stButton > button[kind="secondary"]:hover,
            .st-key-nc_explore_cognitive div.stButton > button[kind="secondary"]:hover,
            .st-key-nc_explore_kubernetes div.stButton > button[kind="secondary"]:hover {{
                border-color: #f2a4b2 !important;
                color: #d91d3f !important;
                -webkit-text-fill-color: #d91d3f !important;
                background: #fff3f5 !important;
            }}

            .st-key-nc_explore_ai div.stButton > button[kind="secondary"]:hover p,
            .st-key-nc_explore_quantum div.stButton > button[kind="secondary"]:hover p,
            .st-key-nc_explore_cognitive div.stButton > button[kind="secondary"]:hover p,
            .st-key-nc_explore_kubernetes div.stButton > button[kind="secondary"]:hover p {{
                color: #d91d3f !important;
                -webkit-text-fill-color: #d91d3f !important;
            }}

            .st-key-nc_explore_ai button p,
            .st-key-nc_explore_quantum button p,
            .st-key-nc_explore_cognitive button p,
            .st-key-nc_explore_kubernetes button p {{
                min-width: 0;
                overflow: hidden;
                color: inherit !important;
                -webkit-text-fill-color: currentColor !important;
                font-size: 12px !important;
                font-weight: 650 !important;
                line-height: 1.2 !important;
                text-overflow: ellipsis;
                white-space: nowrap !important;
            }}

            .st-key-nc_explore_ai button::before,
            .st-key-nc_explore_quantum button::before,
            .st-key-nc_explore_cognitive button::before,
            .st-key-nc_explore_kubernetes button::before {{
                width: 17px;
                height: 17px;
                display: block;
                flex: 0 0 17px;
                background: currentColor;
                content: "";
                -webkit-mask-position: center;
                -webkit-mask-repeat: no-repeat;
                -webkit-mask-size: contain;
                mask-position: center;
                mask-repeat: no-repeat;
                mask-size: contain;
            }}

            .st-key-nc_explore_ai button::before {{
                -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M9.5 4A3.5 3.5 0 0 0 6 7.5c0 .3.04.58.1.85A3.5 3.5 0 0 0 7.5 15H9v3a2 2 0 0 0 4 0V6.5A2.5 2.5 0 0 0 10.5 4Z'/%3E%3Cpath d='M14.5 4A3.5 3.5 0 0 1 18 7.5c0 .3-.04.58-.1.85A3.5 3.5 0 0 1 16.5 15H15'/%3E%3Cpath d='M9 9h2M15 9h2M9 13h2M15 13h2'/%3E%3C/svg%3E");
                mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M9.5 4A3.5 3.5 0 0 0 6 7.5c0 .3.04.58.1.85A3.5 3.5 0 0 0 7.5 15H9v3a2 2 0 0 0 4 0V6.5A2.5 2.5 0 0 0 10.5 4Z'/%3E%3Cpath d='M14.5 4A3.5 3.5 0 0 1 18 7.5c0 .3-.04.58-.1.85A3.5 3.5 0 0 1 16.5 15H15'/%3E%3Cpath d='M9 9h2M15 9h2M9 13h2M15 13h2'/%3E%3C/svg%3E");
            }}

            .st-key-nc_explore_quantum button::before {{
                -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8'%3E%3Ccircle cx='12' cy='12' r='1.5' fill='black'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8' transform='rotate(60 12 12)'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8' transform='rotate(120 12 12)'/%3E%3C/svg%3E");
                mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8'%3E%3Ccircle cx='12' cy='12' r='1.5' fill='black'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8' transform='rotate(60 12 12)'/%3E%3Cellipse cx='12' cy='12' rx='9' ry='3.8' transform='rotate(120 12 12)'/%3E%3C/svg%3E");
            }}

            .st-key-nc_explore_cognitive button::before {{
                -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M8 18H5l1.2-3A7 7 0 1 1 19 11a7 7 0 0 1-7 7Z'/%3E%3Cpath d='M9 10h6M9 13h4'/%3E%3C/svg%3E");
                mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M8 18H5l1.2-3A7 7 0 1 1 19 11a7 7 0 0 1-7 7Z'/%3E%3Cpath d='M9 10h6M9 13h4'/%3E%3C/svg%3E");
            }}

            .st-key-nc_explore_kubernetes button::before {{
                -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m12 3 7.8 4.5v9L12 21l-7.8-4.5v-9Z'/%3E%3Ccircle cx='12' cy='12' r='2.3'/%3E%3Cpath d='M12 5v4.7M18 8.5l-4 2.3M18 15.5l-4-2.3M12 19v-4.7M6 15.5l4-2.3M6 8.5l4 2.3'/%3E%3C/svg%3E");
                mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m12 3 7.8 4.5v9L12 21l-7.8-4.5v-9Z'/%3E%3Ccircle cx='12' cy='12' r='2.3'/%3E%3Cpath d='M12 5v4.7M18 8.5l-4 2.3M18 15.5l-4-2.3M12 19v-4.7M6 15.5l4-2.3M6 8.5l4 2.3'/%3E%3C/svg%3E");
            }}

            [data-testid="stElementContainer"]:has(.nc-explore-label) {{
                margin-top: 36px;
            }}

            .nc-explore-label {{
                display: flex;
                align-items: center;
                gap: 18px;
                color: #536071;
                font-size: 16px;
                font-weight: 520;
                text-align: center;
                text-transform: none;
            }}

            .nc-explore-label::before,
            .nc-explore-label::after {{
                height: 1px;
                flex: 1;
                background: linear-gradient(90deg, transparent, rgba(148, 163, 184, 0.32));
                content: "";
            }}

            .nc-explore-label::after {{
                background: linear-gradient(90deg, rgba(148, 163, 184, 0.32), transparent);
            }}

            .st-key-nc_explore_carousel {{
                width: min(100%, 960px);
                margin: 0 auto;
            }}

            .st-key-nc_explore_carousel
            > div[data-testid="stLayoutWrapper"]
            > div[data-testid="stHorizontalBlock"] {{
                width: 100% !important;
                display: flex !important;
                grid-template-columns: none !important;
                align-items: center;
                gap: 14px;
            }}

            .st-key-nc_explore_carousel
            > div[data-testid="stLayoutWrapper"]
            > div[data-testid="stHorizontalBlock"]
            > div[data-testid="stColumn"] {{
                min-width: 0 !important;
                width: auto !important;
            }}

            .st-key-nc_explore_carousel
            > div[data-testid="stLayoutWrapper"]
            > div[data-testid="stHorizontalBlock"]
            > div[data-testid="stColumn"]:first-child,
            .st-key-nc_explore_carousel
            > div[data-testid="stLayoutWrapper"]
            > div[data-testid="stHorizontalBlock"]
            > div[data-testid="stColumn"]:last-child {{
                flex: 0 0 7.5% !important;
            }}

            .st-key-nc_explore_carousel
            > div[data-testid="stLayoutWrapper"]
            > div[data-testid="stHorizontalBlock"]
            > div[data-testid="stColumn"]:nth-child(2) {{
                flex: 1 1 auto !important;
            }}

            .st-key-nc_explore_grid
            div[data-testid="stHorizontalBlock"] {{
                width: 100% !important;
                display: flex !important;
                grid-template-columns: none !important;
                gap: 14px;
                margin-inline: 0 !important;
                margin-bottom: 14px;
            }}

            .st-key-nc_explore_grid
            div[data-testid="stHorizontalBlock"]
            > div[data-testid="stColumn"] {{
                width: 0 !important;
                min-width: 0 !important;
                flex: 1 1 0 !important;
            }}

            .st-key-nc_explore_grid div.stButton > button {{
                position: relative;
                width: 100% !important;
                height: 106px !important;
                min-height: 106px !important;
                display: flex !important;
                align-items: flex-start !important;
                justify-content: center !important;
                flex-direction: column !important;
                gap: 3px !important;
                padding: 20px 24px 20px 84px !important;
                overflow: hidden !important;
                border: 0 !important;
                border-radius: 18px !important;
                color: #111827 !important;
                background: rgba(255, 255, 255, 0.98) !important;
                box-shadow:
                    0 14px 34px rgba(15, 23, 42, 0.065),
                    0 3px 10px rgba(15, 23, 42, 0.035),
                    inset 0 1px 0 rgba(255, 255, 255, 0.98) !important;
                transition: transform 180ms ease, box-shadow 180ms ease,
                    background 180ms ease;
            }}

            .st-key-nc_explore_grid div.stButton > button:hover {{
                transform: translateY(-2px);
                color: #111827 !important;
                background: linear-gradient(
                    145deg,
                    rgba(255, 255, 255, 0.96),
                    rgba(255, 247, 249, 0.78)
                ) !important;
                box-shadow:
                    0 18px 42px rgba(92, 25, 38, 0.085),
                    0 4px 12px rgba(15, 23, 42, 0.04),
                    inset 0 1px 0 rgba(255, 255, 255, 0.98) !important;
            }}

            .st-key-nc_explore_grid div.stButton > button:focus-visible {{
                outline: 2px solid rgba(245, 27, 63, 0.26) !important;
                outline-offset: 3px !important;
            }}

            .st-key-nc_explore_grid div.stButton > button p {{
                margin: 0 !important;
                overflow: visible !important;
                color: #111827 !important;
                -webkit-text-fill-color: #111827 !important;
                font-size: 16px !important;
                font-weight: 560 !important;
                line-height: 1.3 !important;
                text-align: left !important;
                text-overflow: clip !important;
                white-space: normal !important;
            }}

            .st-key-nc_explore_grid div.stButton > button::before {{
                content: "";
                display: block;
                position: absolute;
                top: 35px;
                left: 28px;
                width: 31px;
                height: 31px;
                flex: 0 0 31px;
                background: #172033;
                -webkit-mask-position: center;
                mask-position: center;
                -webkit-mask-repeat: no-repeat;
                mask-repeat: no-repeat;
                -webkit-mask-size: contain;
                mask-size: contain;
            }}

            .st-key-nc_explore_grid div.stButton > button::after {{
                display: block;
                color: #667085;
                font-size: 14px;
                font-weight: 450;
                line-height: 1.3;
                text-align: left;
            }}

            .st-key-nc_explore_ai button::after {{ content: "systems"; }}
            .st-key-nc_explore_quantum button::after {{ content: "computation"; }}
            .st-key-nc_explore_cognitive button::after {{ content: "minds"; }}
            .st-key-nc_explore_kubernetes button::after {{ content: "infrastructure"; }}
            .st-key-nc_explore_ml button::after {{ content: "patterns"; }}
            .st-key-nc_explore_data button::after {{ content: "evidence"; }}
            .st-key-nc_explore_neural button::after {{ content: "representations"; }}
            .st-key-nc_explore_vision button::after {{ content: "perception"; }}
            .st-key-nc_explore_nlp button::after {{ content: "language"; }}
            .st-key-nc_explore_security button::after {{ content: "resilience"; }}
            .st-key-nc_explore_cloud button::after {{ content: "scale"; }}
            .st-key-nc_explore_robotics button::after {{ content: "autonomy"; }}

            .st-key-nc_explore_ml button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'%3E%3Ccircle cx='5' cy='17' r='2'/%3E%3Ccircle cx='12' cy='7' r='2'/%3E%3Ccircle cx='19' cy='14' r='2'/%3E%3Cpath d='m6.5 15.5 4-6.5M14 8l3.5 4.5M7 17h10'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_data button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2'%3E%3Cellipse cx='12' cy='5' rx='8' ry='3'/%3E%3Cpath d='M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_neural button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8'%3E%3Ccircle cx='5' cy='6' r='2'/%3E%3Ccircle cx='5' cy='18' r='2'/%3E%3Ccircle cx='12' cy='12' r='2'/%3E%3Ccircle cx='19' cy='5' r='2'/%3E%3Ccircle cx='19' cy='19' r='2'/%3E%3Cpath d='m7 7 3.5 3.5M7 17l3.5-3.5M14 11l3.5-4M14 13l3.5 4'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_vision button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2'%3E%3Cpath d='M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z'/%3E%3Ccircle cx='12' cy='12' r='3'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_nlp button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'%3E%3Cpath d='M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-7l-5 3v-3H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z'/%3E%3Cpath d='M7 9h10M7 13h6'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_security button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2'%3E%3Cpath d='M12 3 20 6v5c0 5-3.4 8.3-8 10-4.6-1.7-8-5-8-10V6Z'/%3E%3Cpath d='m8.5 12 2.2 2.2 4.8-5'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_cloud button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2'%3E%3Cpath d='M7 18h11a4 4 0 0 0 .5-8A7 7 0 0 0 5.2 8.2 5 5 0 0 0 7 18Z'/%3E%3C/svg%3E"); }}
            .st-key-nc_explore_robotics button::before {{ -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2'%3E%3Crect x='4' y='7' width='16' height='12' rx='3'/%3E%3Cpath d='M12 3v4M8 19v2M16 19v2'/%3E%3Ccircle cx='9' cy='12' r='1' fill='black'/%3E%3Ccircle cx='15' cy='12' r='1' fill='black'/%3E%3Cpath d='M9 16h6'/%3E%3C/svg%3E"); }}

            .st-key-nc_explore_previous button,
            .st-key-nc_explore_next button {{
                width: 42px !important;
                min-width: 42px !important;
                height: 42px !important;
                min-height: 42px !important;
                padding: 0 !important;
                border: 1px solid rgba(213, 218, 225, 0.92) !important;
                border-radius: 50% !important;
                color: #111827 !important;
                background: rgba(255, 255, 255, 0.94) !important;
                box-shadow: 0 8px 18px rgba(15, 23, 42, 0.06) !important;
            }}

            .st-key-nc_explore_previous button:hover,
            .st-key-nc_explore_next button:hover {{
                border-color: rgba(245, 27, 63, 0.38) !important;
                color: #d91639 !important;
                background: #fffafa !important;
            }}

            .nc-explore-pagination {{
                display: flex;
                justify-content: center;
                gap: 11px;
                margin: 4px auto 0;
            }}

            .nc-explore-pagination span {{
                width: 9px;
                height: 9px;
                border-radius: 50%;
                background: #d5d8dd;
            }}

            .nc-explore-pagination span.is-active {{
                background: #f51b3f;
                box-shadow: 0 0 0 4px rgba(245, 27, 63, 0.08);
            }}

            .nc-explore-footer {{
                margin: 24px auto 0;
                color: #536071;
                font-size: 14px;
                font-weight: 450;
                text-align: center;
            }}

            @media (max-width: 1100px) {{
                [data-testid="stElementContainer"]:has(.nc-landing-brand) {{
                    width: min(calc(100% - 40px), 860px);
                }}

                .nc-landing-heading {{
                    width: min(calc(100% - 40px), 860px);
                    transform: none;
                    font-size: clamp(37px, calc(5.8vw + 2px), 66px);
                    white-space: normal !important;
                }}

                .st-key-nc_landing_composer,
                [data-testid="stElementContainer"]:has(.nc-explore-label) {{
                    width: min(calc(100% - 40px), 860px);
                }}

                .nc-landing-subtitle {{
                    width: min(calc(100% - 20px), 1000px);
                    font-size: clamp(11px, 2.1cqw, 23px);
                    white-space: nowrap;
                }}

                .st-key-nc_explore_carousel {{
                    width: min(calc(100% - 20px), 900px);
                }}

                .st-key-nc_explore_grid div.stButton > button {{
                    padding-left: 66px !important;
                    padding-right: 16px !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::before {{
                    left: 22px;
                }}

                div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai) {{
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                    gap: 8px;
                }}
            }}

            @media (max-width: 760px) {{
                [data-testid="stElementContainer"]:has(.nc-landing-brand) {{
                    margin-top: 0;
                }}

                .nc-landing-brand {{
                    grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
                }}

                .nc-landing-brand-left {{
                    gap: 7px;
                }}

                .nc-landing-brand img {{
                    width: 58px;
                    height: 58px;
                    flex-basis: 58px;
                }}

                .nc-landing-wordmark {{
                    font-size: 35px;
                }}

                .nc-landing-heading {{
                    max-width: 92%;
                    margin-top: 18px;
                    transform: none;
                    font-size: clamp(34px, calc(9.2vw + 2px), 51px);
                    font-weight: 610;
                    line-height: 1.16;
                    white-space: normal !important;
                }}

                .nc-landing-subtitle {{
                    max-width: 92%;
                    height: 3.4em;
                    margin-bottom: 22px;
                    color: #171717;
                    font-size: clamp(15px, 4.2vw, 17px);
                    white-space: normal;
                }}

                .nc-landing-subtitle__line {{
                    width: 100%;
                    max-width: 100%;
                    overflow: visible !important;
                    clip-path: none !important;
                    line-height: 1.4;
                    white-space: normal;
                    text-wrap: balance;
                }}

                .nc-landing-subtitle__line--two-stage {{
                    overflow: visible;
                    clip-path: none;
                    white-space: normal;
                    animation-timing-function: linear;
                }}

                .nc-landing-subtitle__line--two-stage:nth-child(2) {{
                    animation-name: nc-mobile-subtitle-parent-2;
                }}

                .nc-landing-subtitle__line--two-stage:nth-child(3) {{
                    animation-name: nc-mobile-subtitle-parent-3;
                }}

                .nc-landing-subtitle__line--two-stage:nth-child(4) {{
                    animation-name: nc-mobile-subtitle-parent-4;
                }}

                .nc-landing-subtitle__line--two-stage:nth-child(5) {{
                    animation-name: nc-mobile-subtitle-parent-5;
                }}

                .nc-landing-subtitle__line--two-stage .nc-landing-subtitle__segment {{
                    display: block;
                    width: 100%;
                    max-width: 100%;
                    margin-inline: auto;
                    overflow: visible;
                    opacity: 0;
                    clip-path: none !important;
                    white-space: normal;
                    animation-duration: 28s;
                    animation-timing-function: steps(var(--segment-chars), end);
                    animation-iteration-count: infinite;
                }}

                .nc-landing-subtitle__mobile-break {{ display: none; }}
                .nc-landing-subtitle__line:nth-child(2) .nc-landing-subtitle__segment:first-child {{ animation-name: nc-mobile-subtitle-2a; }}
                .nc-landing-subtitle__line:nth-child(2) .nc-landing-subtitle__segment:last-child {{ animation-name: nc-mobile-subtitle-2b; }}
                .nc-landing-subtitle__line:nth-child(3) .nc-landing-subtitle__segment:first-child {{ animation-name: nc-mobile-subtitle-3a; }}
                .nc-landing-subtitle__line:nth-child(3) .nc-landing-subtitle__segment:last-child {{ animation-name: nc-mobile-subtitle-3b; }}
                .nc-landing-subtitle__line:nth-child(4) .nc-landing-subtitle__segment:first-child {{ animation-name: nc-mobile-subtitle-4a; }}
                .nc-landing-subtitle__line:nth-child(4) .nc-landing-subtitle__segment:last-child {{ animation-name: nc-mobile-subtitle-4b; }}
                .nc-landing-subtitle__line:nth-child(5) .nc-landing-subtitle__segment:first-child {{ animation-name: nc-mobile-subtitle-5a; }}
                .nc-landing-subtitle__line:nth-child(5) .nc-landing-subtitle__segment:last-child {{ animation-name: nc-mobile-subtitle-5b; }}
                .nc-landing-subtitle__line:nth-child(6) .nc-landing-subtitle__segment:first-child {{ animation-name: nc-mobile-subtitle-6a; }}
                .nc-landing-subtitle__line:nth-child(6) .nc-landing-subtitle__segment:last-child {{ animation-name: nc-mobile-subtitle-6b; }}

                .nc-landing-subtitle__line--two-stage:nth-child(6) {{
                    animation-name: nc-mobile-subtitle-parent-6;
                }}

                @keyframes nc-mobile-subtitle-parent-2 {{
                    0%, 14.27% {{ opacity: 0; }}
                    14.28%, 28.55% {{ opacity: 1; }}
                    28.56%, 100% {{ opacity: 0; }}
                }}

                @keyframes nc-mobile-subtitle-parent-3 {{
                    0%, 28.55% {{ opacity: 0; }}
                    28.56%, 42.84% {{ opacity: 1; }}
                    42.85%, 100% {{ opacity: 0; }}
                }}

                @keyframes nc-mobile-subtitle-parent-4 {{
                    0%, 42.84% {{ opacity: 0; }}
                    42.85%, 57.12% {{ opacity: 1; }}
                    57.13%, 100% {{ opacity: 0; }}
                }}

                @keyframes nc-mobile-subtitle-parent-5 {{
                    0%, 57.12% {{ opacity: 0; }}
                    57.13%, 71.41% {{ opacity: 1; }}
                    71.42%, 100% {{ opacity: 0; }}
                }}

                @keyframes nc-mobile-subtitle-parent-6 {{
                    0%, 71.41% {{ opacity: 0; }}
                    71.42%, 85.69% {{ opacity: 1; }}
                    85.70%, 100% {{ opacity: 0; }}
                }}

                @keyframes nc-mobile-subtitle-2a {{
                    0%, 14.27% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    14.28% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    19.63%, 28.55% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    28.56%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-2b {{
                    0%, 19.62% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    19.63% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    24.98%, 28.55% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    28.56%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-3a {{
                    0%, 28.55% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    28.56% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    33.91%, 42.84% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    42.85%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-3b {{
                    0%, 33.90% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    33.91% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    39.26%, 42.84% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    42.85%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-4a {{
                    0%, 42.84% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    42.85% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    48.20%, 57.12% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    57.13%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-4b {{
                    0%, 48.19% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    48.20% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    53.55%, 57.12% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    57.13%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-5a {{
                    0%, 57.12% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    57.13% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    62.48%, 71.41% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    71.42%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-5b {{
                    0%, 62.47% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    62.48% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    67.83%, 71.41% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    71.42%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-6a {{
                    0%, 71.41% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    71.42% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    76.77%, 85.69% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    85.70%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                @keyframes nc-mobile-subtitle-6b {{
                    0%, 76.76% {{ opacity: 0; clip-path: inset(0 100% 0 0); }}
                    76.77% {{ opacity: 1; clip-path: inset(0 100% 0 0); }}
                    82.12%, 85.69% {{ opacity: 1; clip-path: inset(0 0 0 0); }}
                    85.70%, 100% {{ opacity: 0; clip-path: inset(0 0 0 0); }}
                }}

                .st-key-nc_landing_composer {{
                    width: calc(100% - 18px);
                    padding: 7px 8px 8px;
                    border-radius: 18px;
                }}

                div[data-testid="stHorizontalBlock"]:has(.st-key-nc_top_interrogate) {{
                    width: min(calc(100% - 34px), 350px);
                    gap: 12px;
                }}

                .st-key-nc_top_interrogate div.stButton > button[kind="secondary"],
                .st-key-nc_top_illustrate div.stButton > button[kind="secondary"],
                .st-key-nc_top_interrogate div[data-testid="stFormSubmitButton"] > button,
                .st-key-nc_top_illustrate div[data-testid="stFormSubmitButton"] > button {{
                    height: 44px !important;
                    min-height: 44px !important;
                    padding-inline: 10px !important;
                }}

                div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai) {{
                    width: calc(100% - 18px);
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                    gap: 8px;
                }}

                [data-testid="stElementContainer"]:has(.nc-explore-label) {{
                    width: calc(100% - 18px);
                }}

                .st-key-nc_explore_carousel {{
                    width: calc(100% - 4px);
                }}

                .st-key-nc_explore_carousel
                > div[data-testid="stLayoutWrapper"]
                > div[data-testid="stHorizontalBlock"] {{
                    gap: 5px;
                }}

                .st-key-nc_explore_grid
                div[data-testid="stHorizontalBlock"] {{
                    gap: 8px;
                    margin-bottom: 8px;
                }}

                .st-key-nc_explore_grid div.stButton > button {{
                    height: 96px !important;
                    min-height: 96px !important;
                    padding: 16px 12px 16px 52px !important;
                    border-radius: 15px !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::before {{
                    top: 34px;
                    left: 16px;
                    width: 24px;
                    height: 24px;
                }}

                .st-key-nc_explore_grid div.stButton > button p {{
                    font-size: 13px !important;
                    overflow-wrap: normal !important;
                    word-break: normal !important;
                    hyphens: none !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::after {{
                    font-size: 12px;
                }}

                .st-key-nc_explore_previous button,
                .st-key-nc_explore_next button {{
                    width: 34px !important;
                    min-width: 34px !important;
                    height: 34px !important;
                    min-height: 34px !important;
                }}
            }}

            @media (min-width: 761px) and (max-width: 900px) {{
                .st-key-nc_explore_carousel
                > div[data-testid="stLayoutWrapper"]
                > div[data-testid="stHorizontalBlock"] {{
                    gap: 7px;
                }}

                .st-key-nc_explore_carousel
                > div[data-testid="stLayoutWrapper"]
                > div[data-testid="stHorizontalBlock"]
                > div[data-testid="stColumn"]:first-child,
                .st-key-nc_explore_carousel
                > div[data-testid="stLayoutWrapper"]
                > div[data-testid="stHorizontalBlock"]
                > div[data-testid="stColumn"]:last-child {{
                    flex-basis: 6% !important;
                }}

                .st-key-nc_explore_grid div.stButton > button {{
                    height: 94px !important;
                    min-height: 94px !important;
                    padding: 15px 10px 15px 48px !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::before {{
                    top: 33px;
                    left: 15px;
                    width: 23px;
                    height: 23px;
                }}

                .st-key-nc_explore_grid div.stButton > button p {{
                    font-size: 13px !important;
                    overflow-wrap: normal !important;
                    word-break: normal !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::after {{
                    font-size: 12px;
                }}
            }}

            @media (max-width: 420px) {{
                .st-key-nc_explore_grid div.stButton > button {{
                    height: 112px !important;
                    min-height: 112px !important;
                }}

                .st-key-nc_explore_grid div.stButton > button p {{
                    font-size: 12px !important;
                    line-height: 1.2 !important;
                }}

                .st-key-nc_explore_grid div.stButton > button::after {{
                    max-width: 100%;
                    font-size: 11px;
                    line-height: 1.2;
                    white-space: normal;
                    overflow-wrap: normal;
                    word-break: normal;
                }}
            }}

            @media (max-width: 380px) {{
                .st-key-nc_explore_grid div[data-testid="stHorizontalBlock"] {{
                    display: grid !important;
                    grid-template-columns: minmax(0, 1fr) !important;
                }}

                .st-key-nc_explore_grid div[data-testid="stHorizontalBlock"]
                > div[data-testid="stColumn"] {{
                    width: 100% !important;
                    min-width: 0 !important;
                    flex: none !important;
                }}

                .st-key-nc_explore_grid div.stButton > button {{
                    height: 82px !important;
                    min-height: 82px !important;
                    padding: 13px 14px 13px 50px !important;
                }}

                .st-key-nc_explore_ai button,
                .st-key-nc_explore_quantum button,
                .st-key-nc_explore_cognitive button,
                .st-key-nc_explore_kubernetes button {{
                    gap: 5px;
                }}

                .st-key-nc_explore_ai button::before,
                .st-key-nc_explore_quantum button::before,
                .st-key-nc_explore_cognitive button::before,
                .st-key-nc_explore_kubernetes button::before {{
                    top: 29px;
                    left: 16px;
                    width: 22px;
                    height: 22px;
                    flex-basis: 22px;
                }}

                .st-key-nc_explore_ai button p,
                .st-key-nc_explore_quantum button p,
                .st-key-nc_explore_cognitive button p,
                .st-key-nc_explore_kubernetes button p {{
                    font-size: 11px !important;
                    text-overflow: clip;
                }}
            }}
            </style>
            <div class="nc-landing-marker"></div>
            <div class="nc-landing-brand">
              <div class="nc-landing-brand-left">
                <img src="data:image/png;base64,{icon_data}" alt="">
                <span class="nc-landing-wordmark">InI</span>
              </div>
              <span class="nc-landing-wordmark nc-landing-wordmark-dot nc-landing-wordmark-accent">.</span>
              <span class="nc-landing-wordmark nc-landing-wordmark-accent">ai</span>
            </div>
            <div class="nc-landing-heading">What would you like to understand?</div>
            """,
            unsafe_allow_html=True,
        )
        render_landing_guidance()

        run = False
        illustrate_run = False
        explore_topic = None

        with st.form("nc_top_action_form", border=False):
            with st.container(key="nc_landing_composer"):
                top_prompt = st.text_area(
                    "NC_TOP_TOPIC",
                    placeholder="Ask InI anything...",
                    key="chat_top_topic_input",
                    label_visibility="collapsed",
                    height=70,
                )

            action_cols = st.columns(2, gap="small")
            with action_cols[0]:
                run = st.form_submit_button(
                    "Interrogate",
                    key="nc_top_interrogate",
                    type="secondary",
                    width="stretch",
                )
            with action_cols[1]:
                illustrate_run = st.form_submit_button(
                    "Illustrate",
                    key="nc_top_illustrate",
                    type="secondary",
                    width="stretch",
                )

        if update_is_visible:
            update_action = render_new_chat_update(
                icon_data=f"data:image/png;base64,{icon_data}",
                version=NEW_CHAT_UPDATE_VERSION,
                visitor_id=st.session_state.visitor_id,
                force_open=force_update_open,
                key=(
                    "ini-new-chat-update-v018-"
                    + ("manual" if force_update_open else "auto")
                ),
            )
            if update_action == "dismiss":
                st.session_state[update_dismissed_key] = True
                st.session_state.pop("_nc_force_update_version", None)
                if show_update:
                    _reset_query_to_page("chat")
                st.rerun()
            if update_action == "explore-subject":
                st.session_state._nc_prefill_subject_prompt = True
                st.session_state.pop("_nc_force_update_version", None)
                if show_update:
                    _reset_query_to_page("chat")
                st.rerun()

        st.markdown(
            '<div class="nc-explore-label">Explore a direction</div>',
            unsafe_allow_html=True,
        )
        explore_items = [
            ("Artificial intelligence", "nc_explore_ai"),
            ("Quantum computing", "nc_explore_quantum"),
            ("Cognitive science", "nc_explore_cognitive"),
            ("Kubernetes", "nc_explore_kubernetes"),
            ("Machine learning", "nc_explore_ml"),
            ("Data science", "nc_explore_data"),
            ("Neural networks", "nc_explore_neural"),
            ("Computer vision", "nc_explore_vision"),
            ("Natural language processing", "nc_explore_nlp"),
            ("Cybersecurity", "nc_explore_security"),
            ("Cloud computing", "nc_explore_cloud"),
            ("Robotics", "nc_explore_robotics"),
        ]
        explore_page_count = len(explore_items) // 4
        st.session_state.setdefault("nc_explore_page", 0)
        explore_page = int(st.session_state.get("nc_explore_page", 0)) % explore_page_count
        page_items = explore_items[explore_page * 4 : (explore_page + 1) * 4]

        with st.container(key="nc_explore_carousel"):
            previous_col, cards_col, next_col = st.columns(
                [0.075, 0.85, 0.075],
                vertical_alignment="center",
                gap="small",
            )
            with previous_col:
                if st.button(
                    "‹",
                    key="nc_explore_previous",
                    help="Previous topics",
                    width="content",
                ):
                    st.session_state.nc_explore_page = (
                        explore_page - 1
                    ) % explore_page_count
                    st.rerun()

            with cards_col:
                with st.container(key="nc_explore_grid"):
                    for row_start in (0, 2):
                        row_cols = st.columns(2, gap="small")
                        for col, (label, key) in zip(
                            row_cols,
                            page_items[row_start : row_start + 2],
                        ):
                            with col:
                                if st.button(label, key=key, width="stretch"):
                                    explore_topic = label

            with next_col:
                if st.button(
                    "›",
                    key="nc_explore_next",
                    help="Next topics",
                    width="content",
                ):
                    st.session_state.nc_explore_page = (
                        explore_page + 1
                    ) % explore_page_count
                    st.rerun()

        pagination_dots = "".join(
            '<span class="is-active"></span>' if index == explore_page else "<span></span>"
            for index in range(explore_page_count)
        )
        st.markdown(
            f'<div class="nc-explore-pagination">{pagination_dots}</div>'
            '<div class="nc-explore-footer">'
            'Questions become maps. Maps become understanding.'
            '</div>',
            unsafe_allow_html=True,
        )

        # Dispatch outside this panel so no response is emitted alongside
        # stale landing cards during Streamlit's incremental rerender.
        return top_prompt, run, illustrate_run, explore_topic


    def _render_new_chat_bottom_uib_styles() -> None:
        st.markdown(
            """
            <style>
            /* A previous run's loading message must not fade into the answer
               while Streamlit incrementally replaces the old timeline. */
            [data-testid="stElementContainer"][data-stale="true"] .nc-generation-placeholder {
                display: none !important;
            }

            div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                position: fixed;
                z-index: 50;
                right: auto;
                bottom: 18px;
                left: 50%;
                width: min(980px, calc(100vw - 32px));
                margin: 0;
                padding: 7px 8px 7px 16px;
                display: flex;
                align-items: center;
                gap: 8px;
                flex-wrap: nowrap;
                border: 1px solid rgba(15, 23, 42, 0.065);
                border-radius: 18px;
                background: rgba(255, 255, 255, 0.985);
                box-shadow:
                    0 12px 32px rgba(15, 23, 42, 0.055),
                    0 2px 8px rgba(15, 23, 42, 0.025),
                    inset 0 0 0 1px rgba(255, 255, 255, 0.82);
                transform: translateX(-50%);
            }

            .st-key-nc_bottom_composer [data-testid="InputInstructions"],
            .st-key-nc_bottom_composer [data-testid="stInputInstructions"] {
                display: none !important;
            }

            [data-testid="stAppViewContainer"]:has(
                [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
            ) div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                left: calc(50% + 128px);
                width: min(980px, calc(100vw - 288px));
            }

            @media (min-width: 721px) {
                [data-testid="stAppViewContainer"]:has(
                    [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
                ) div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                    left: calc(50% + 144px);
                    width: min(980px, calc(100vw - 320px));
                }
            }

            [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                padding-bottom: 112px !important;
            }

            [data-testid="stMain"]:has(.nc-pending-screen) {
                position: relative;
            }

            [data-testid="stMain"]:has(.nc-pending-screen)::before {
                position: absolute;
                z-index: 20;
                inset: 0;
                min-height: 100%;
                background: #ffffff;
                content: "";
                pointer-events: none;
            }

            [data-testid="stElementContainer"]:has(.nc-pending-query),
            [data-testid="stElementContainer"]:has(.nc-generation-placeholder) {
                position: relative;
                z-index: 30;
            }

            .nc-pending-query {
                position: fixed !important;
                z-index: 30;
                top: 104px;
                right: 32px;
                left: 32px;
                margin: 0 !important;
            }

            [data-testid="stAppViewContainer"]:has(
                [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
            ) .nc-pending-query {
                left: 288px;
            }

            [data-testid="stMain"]:has(.nc-pending-screen)
            .nc-generation-placeholder {
                position: fixed;
                z-index: 30;
                top: 194px;
                left: 96px;
                width: min(920px, calc(100vw - 64px));
                margin: 0;
                transform: none;
            }

            [data-testid="stAppViewContainer"]:has(
                [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
            ) [data-testid="stMain"]:has(.nc-pending-screen)
            .nc-generation-placeholder {
                left: 352px;
                width: min(920px, calc(100vw - 384px));
            }

            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_quantum),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_cognitive),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_kubernetes),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_ai),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_quantum),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_cognitive),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_kubernetes) {
                display: none !important;
            }

            /* These styles load before landing or timeline content. Hide the
               landing heading only when the active composer is present. */
            [data-testid="stMain"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
            [data-testid="stElementContainer"]:has(.nc-explore-label) {
                display: none !important;
            }

            [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"])::after {
                position: fixed;
                z-index: 40;
                right: 0;
                bottom: 0;
                left: 0;
                height: 88px;
                background: #ffffff;
                content: "";
                pointer-events: none;
            }

            [data-testid="stAppViewContainer"]:has(
                [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
            ) [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"])::after {
                left: 256px;
            }

            .nc-generation-placeholder {
                width: min(100%, 920px);
                min-height: 0;
                margin: 14px 0 20px;
                padding: 4px 0;
                border: 0;
                border-radius: 0;
                background: transparent;
                box-shadow: none;
            }

            .nc-generation-copy {
                display: flex;
                align-items: center;
                gap: 10px;
                margin: 0;
                color: #5f6b7c;
                font-size: 16px;
                font-weight: 500;
                line-height: 1.4;
            }

            .nc-generation-icon {
                width: 15px;
                height: 25px;
                display: block;
                flex: 0 0 auto;
                object-fit: contain;
                animation: nc-generation-icon-breathe 1.45s ease-in-out infinite;
            }

            @keyframes nc-generation-icon-breathe {
                0%, 100% { opacity: 0.42; transform: scale(0.92); }
                50% { opacity: 1; transform: scale(1); }
            }

            div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
            > div[data-testid="stColumn"]:first-child {
                width: 0 !important;
                min-width: 0 !important;
                flex: 1 1 auto !important;
            }

            div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
            > div[data-testid="stColumn"]:nth-child(2) {
                width: 116px !important;
                min-width: 116px !important;
                flex: 0 0 116px !important;
            }

            div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
            > div[data-testid="stColumn"]:nth-child(3) {
                width: 116px !important;
                min-width: 116px !important;
                flex: 0 0 116px !important;
            }

            div[data-testid="stTextInput"]:has(input[aria-label="NC_BOTTOM_TOPIC"]),
            div[data-testid="stTextInput"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) > div,
            div[data-testid="stTextInput"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
            [data-testid="stTextInputRootElement"] {
                border: 0 !important;
                outline: 0 !important;
                background: transparent !important;
                box-shadow: none !important;
            }

            div[data-testid="stTextInput"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) div {
                background-color: transparent !important;
                background-image: none !important;
                box-shadow: none !important;
            }

            input[aria-label="NC_BOTTOM_TOPIC"],
            input[aria-label="NC_BOTTOM_TOPIC"]:focus,
            input[aria-label="NC_BOTTOM_TOPIC"]:active {
                width: 100% !important;
                height: 44px !important;
                min-height: 44px !important;
                padding: 0 !important;
                border: 0 !important;
                border-radius: 12px !important;
                outline: 0 !important;
                color: #111827 !important;
                background: transparent !important;
                box-shadow: none !important;
                font-size: 14px !important;
                caret-color: #f51b3f;
            }

            input[aria-label="NC_BOTTOM_TOPIC"]:-webkit-autofill,
            input[aria-label="NC_BOTTOM_TOPIC"]:-webkit-autofill:hover,
            input[aria-label="NC_BOTTOM_TOPIC"]:-webkit-autofill:focus {
                -webkit-text-fill-color: #111827 !important;
                -webkit-box-shadow: 0 0 0 1000px #ffffff inset !important;
                box-shadow: 0 0 0 1000px #ffffff inset !important;
            }

            .st-key-nc_bottom_interrogate div.stButton > button,
            .st-key-nc_bottom_illustrate div.stButton > button,
            .st-key-nc_bottom_interrogate div[data-testid="stFormSubmitButton"] > button,
            .st-key-nc_bottom_illustrate div[data-testid="stFormSubmitButton"] > button {
                width: 100% !important;
                min-width: 0 !important;
                height: 40px !important;
                min-height: 40px !important;
                max-height: 40px !important;
                padding: 0 12px !important;
                margin: 0 !important;
                justify-content: center !important;
                overflow: hidden !important;
                border: 1px solid #071126 !important;
                border-radius: 14px !important;
                color: #ffffff !important;
                -webkit-text-fill-color: #ffffff !important;
                background: #071126 !important;
                box-shadow: none !important;
                white-space: nowrap !important;
            }

            .st-key-nc_bottom_interrogate div.stButton > button:hover,
            .st-key-nc_bottom_illustrate div.stButton > button:hover,
            .st-key-nc_bottom_interrogate div[data-testid="stFormSubmitButton"] > button:hover,
            .st-key-nc_bottom_illustrate div[data-testid="stFormSubmitButton"] > button:hover {
                border-color: #111d35 !important;
                background: #111d35 !important;
            }

            .st-key-nc_bottom_interrogate div.stButton > button p,
            .st-key-nc_bottom_interrogate div.stButton > button span,
            .st-key-nc_bottom_illustrate div.stButton > button p,
            .st-key-nc_bottom_illustrate div.stButton > button span,
            .st-key-nc_bottom_interrogate div[data-testid="stFormSubmitButton"] > button p,
            .st-key-nc_bottom_interrogate div[data-testid="stFormSubmitButton"] > button span,
            .st-key-nc_bottom_illustrate div[data-testid="stFormSubmitButton"] > button p,
            .st-key-nc_bottom_illustrate div[data-testid="stFormSubmitButton"] > button span {
                margin: 0 !important;
                color: #ffffff !important;
                -webkit-text-fill-color: #ffffff !important;
                font-size: 12px !important;
                font-weight: 800 !important;
                line-height: 1.4 !important;
                letter-spacing: 0 !important;
                white-space: nowrap !important;
                overflow-wrap: normal !important;
                word-break: keep-all !important;
            }

            .st-key-nc_bottom_interrogate button [data-testid="stMarkdownContainer"],
            .st-key-nc_bottom_illustrate button [data-testid="stMarkdownContainer"] {
                overflow: visible !important;
            }

            @media (max-width: 560px) {
                .nc-pending-query {
                    top: 82px;
                    right: 16px;
                    left: 16px !important;
                }

                [data-testid="stMain"]:has(.nc-pending-screen)
                .nc-generation-placeholder,
                [data-testid="stAppViewContainer"]:has(
                    [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
                ) [data-testid="stMain"]:has(.nc-pending-screen)
                .nc-generation-placeholder {
                    top: 166px;
                    left: 16px;
                    width: calc(100vw - 32px);
                    transform: none;
                }

                div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                    bottom: calc(58px + env(safe-area-inset-bottom));
                    width: calc(100% - 12px);
                    padding: 7px;
                    display: grid !important;
                    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
                    gap: 7px;
                }

                [data-testid="stAppViewContainer"]:has(
                    [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
                ) div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                    left: 50%;
                    width: calc(100% - 12px);
                    transform: translateX(-50%);
                }

                [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"]) {
                    padding-bottom: calc(196px + env(safe-area-inset-bottom)) !important;
                }

                [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"])::after,
                [data-testid="stAppViewContainer"]:has(
                    [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
                ) [data-testid="stMainBlockContainer"]:has(input[aria-label="NC_BOTTOM_TOPIC"])::after {
                    left: 0;
                    height: calc(176px + env(safe-area-inset-bottom));
                }

                div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
                > div[data-testid="stColumn"]:first-child {
                    width: auto !important;
                    min-width: 0 !important;
                    grid-column: 1 / -1;
                    flex: none !important;
                }

                div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
                > div[data-testid="stColumn"]:nth-child(2),
                div[data-testid="stHorizontalBlock"]:has(input[aria-label="NC_BOTTOM_TOPIC"])
                > div[data-testid="stColumn"]:nth-child(3) {
                    width: auto !important;
                    min-width: 0 !important;
                    flex: none !important;
                }

                input[aria-label="NC_BOTTOM_TOPIC"] {
                    height: 40px !important;
                    min-height: 40px !important;
                    padding-inline: 9px !important;
                }

                .st-key-nc_bottom_interrogate div.stButton > button,
                .st-key-nc_bottom_illustrate div.stButton > button,
                .st-key-nc_bottom_interrogate div[data-testid="stFormSubmitButton"] > button,
                .st-key-nc_bottom_illustrate div[data-testid="stFormSubmitButton"] > button {
                    height: 38px !important;
                    min-height: 38px !important;
                    max-height: 38px !important;
                }
            }
            </style>
            """,
            unsafe_allow_html=True,
        )

    submitted_text = ""

    def _submitted_text():
        pending = st.session_state.get("_nc_pending_request") or {}
        return pending.get("submitted_text") or submitted_text

    def _save_chat_choices(prompt, action, question, rows):
        original = submitted_text or prompt
        if not submitted_text:
            _record_chat_query(original, action)
        turn = dict(prompt=original, text=question, ts=now_label(),
                    intent="abbreviation_clarification", response_mode="conversation",
                    suppress_profile=True, show_followups=False, choice_rows=rows,
                    choice_action=action)
        if _session_has_existing_timeline():
            _append_nc_message(original, turn)
        else:
            st.session_state.chat["topic"] = original
            st.session_state.chat_root_topic = original
            st.session_state.chat_direct_answer = turn
            st.session_state.chat_root_direct_answer = turn
        st.session_state.nc_started = True
        _persist_new_chat_session()
        _advance_new_chat_composer()
        st.rerun()

    def _render_saved_choices(turn, key):
        selected = render_trail_rows(
            turn["choice_rows"], "choices-" + key, heading="",
            disabled=bool(st.session_state.get("_nc_generating") or st.session_state.get("_nc_pending_request")),
        )
        if selected:
            if selected["action"] == "overview":
                _queue_new_chat_request(selected["query"], "interrogate", offer_subject_choice=False)
            else:
                _submit_learning_query(selected["query"], turn["choice_action"], chosen=True)

    def _submit_learning_query(prompt, action, *, chosen=False):
        """Resolve before curriculum/subject routing, for both composers."""
        nonlocal submitted_text
        prompt = prompt.strip()
        if not prompt:
            return
        st.session_state.pop("_ini_subject_choice", None)
        if not chosen:
            _render_nc_user_bubble(prompt, now_label(), query_mode=action)
            if action != "interrogate" or not qc_ui.learning_subject_candidate(prompt):
                submitted_text = prompt
                _record_chat_query(prompt, action)
                _persist_new_chat_session()
        if not chosen and not _local_conversation_answer(
                prompt, st.session_state.get("chat_user_profile") or {}):
            previous = ""
            if _session_has_existing_timeline():
                previous = _latest_meaningful_chat_topic()
                branches = st.session_state.chat_branch_answers or []
                last = branches[-1] if branches else {}
                payload = st.session_state.chat_root_direct_answer
                if branches:
                    payload = last.get("direct_answer") if isinstance(last, dict) else None
                if isinstance(payload, dict):
                    profile = payload.get("topic_profile") or {}
                    if payload.get("response_mode") == "conversation":
                        previous = ""
                    elif isinstance(profile, dict) and profile.get("Subject"):
                        previous = str(profile["Subject"]) + " — " + previous
            choices = inspect_query(st.session_state.api_base, prompt, previous)
            if len(choices) > 1:
                _save_chat_choices(prompt, action, "Which meaning did you have in mind?", [
                    dict(action=str(i), title=item["label"], description="",
                         icon="arrow_forward", query=item["query"])
                    for i, item in enumerate(choices)
                ])
            if choices:
                prompt = choices[0]["query"]
        if not qc_ui.maybe_start_qc(
            prompt, action, st.session_state.visitor_id, st.session_state.api_base,
            _attach_curriculum_to_new_chat, _advance_new_chat_composer,
        ):
            _queue_new_chat_request(prompt, action)

    def _render_new_chat_bottom_uib() -> None:
        run = False
        illustrate_run = False
        composer_revision = st.session_state._nc_bottom_composer_revision
        composer_key = f"chat_bottom_topic_input_{composer_revision}"

        with st.form(
            f"nc_bottom_action_form_{composer_revision}",
            border=False,
        ):
            with st.container(key="nc_bottom_composer"):
                input_col, int_col, ill_col = st.columns(
                    [8.5, 1.4, 1.4],
                    gap="small"
                )

                with input_col:
                    bottom_prompt = st.text_input(
                        "NC_BOTTOM_TOPIC",
                        key=composer_key,
                        label_visibility="collapsed",
                        placeholder="Ask InI anything to continue...",
                    )

                with int_col:
                    run = st.form_submit_button(
                        "Interrogate",
                        key="nc_bottom_interrogate",
                        width="stretch",
                    )

                with ill_col:
                    illustrate_run = st.form_submit_button(
                        "Illustrate",
                        key="nc_bottom_illustrate",
                        width="stretch",
                    )

        if illustrate_run:
            _submit_learning_query(bottom_prompt, "illustrate")

        if run:
            _submit_learning_query(bottom_prompt, "interrogate")

    # Keep composer styling alive before any slow/streamed timeline rendering.
    # Otherwise the previous-run UIB briefly reverts to a faint inline form
    # while the subject map and chapter path are being painted above it.
    _render_new_chat_bottom_uib_styles()

    # Auto-run FUQ opened in a new tab for New Chat
    if chat_q and st.session_state.chat_seed_done != chat_q:
        try:
            if chat_sid:
                _load_new_chat_session(chat_sid)

            with st.spinner("Generating details... please wait."):
                resp = fetch_study(chat_q, mode="focused")
                answer = normalize_whitespace_for_readability(
                    normalize_mojibake(resp.get("answer", "") or "")
                ).strip() or "No answer generated."

                followups = resp.get("followups") or []
                _append_chat_branch(chat_q, "fuq")

                st.session_state.chat_direct_answer = {
                    "prompt": chat_q,
                    "text": answer,
                    "incomplete": bool(resp.get("incomplete")),
                    "stop_reason": resp.get("stop_reason") or None,
                    "mode": "focused",
                    "followups": followups,
                    "ts": now_label()
                }

                st.session_state.chat["interrogate"] = None
                st.session_state.chat_intro = ""
                st.session_state.chat_answers = {}
                st.session_state.chat_followups = {}
                st.session_state.chat_open_questions = set()
                st.session_state.chat_visited_questions = set()
                st.session_state.chat_seed_done = chat_q
                _persist_new_chat_session(st.session_state.chat_active_id or st.session_state.chat_loaded_sid)
            st.rerun()
        except Exception as e:
            st.error(f"Error auto-running chat FUQ: {e}")


    subject_choice = st.session_state.get("_ini_subject_choice")
    if isinstance(subject_choice, dict):
        if (subject_choice.get("owner") != st.session_state.visitor_id
                or subject_choice.get("chat") != st.session_state.chat_active_id):
            st.session_state.pop("_ini_subject_choice", None)
        else:
            choice = render_subject_choice(subject_choice["subject"])
            if choice:
                st.session_state.pop("_ini_subject_choice", None)
                if choice == "overview":
                    _queue_new_chat_request(subject_choice["prompt"], "interrogate", offer_subject_choice=False)
                elif choice == "study":
                    qc_ui.maybe_start_qc(
                        f"Teach me {subject_choice['subject']} as a subject", "interrogate",
                        st.session_state.visitor_id, st.session_state.api_base,
                        _attach_curriculum_to_new_chat, _advance_new_chat_composer,
                    )
                elif not _session_has_existing_timeline():
                    st.session_state.nc_started = False
                st.rerun()
            _render_new_chat_bottom_uib()
            return

    pending_qc = st.session_state.get("qc_pending_request")
    pending_qc_continuation = (
        pending_qc
        if isinstance(pending_qc, dict) and _session_has_existing_timeline()
        else None
    )
    active_qc_id = st.session_state.get("qc_active_id")
    if active_qc_id and _session_has_existing_root() and not any(
        isinstance(item, dict)
        and item.get("kind") == "curriculum"
        and item.get("curriculum_id") == active_qc_id
        for item in st.session_state.chat_branch_answers
    ):
        active_qc_state = st.session_state.get("qc_state") or qc_ui.load_curriculum(
            st.session_state.visitor_id,
            active_qc_id,
        )
        if isinstance(active_qc_state, dict):
            st.session_state.qc_state = active_qc_state
            subject = (active_qc_state.get("subject") or "Subject learning").strip()
            prompt = (
                active_qc_state.get("request_prompt")
                or f"Teach me {subject} as a subject"
            ).strip()
            st.session_state.chat_branch_answers.append({
                "kind": "curriculum",
                "topic": prompt,
                "subject": subject,
                "curriculum_id": active_qc_id,
                "ts": now_label(),
            })
            _persist_new_chat_session()
    if isinstance(pending_qc, dict) and pending_qc_continuation is None:
        st.markdown(
            """
            <style>
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_quantum),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_cognitive),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_kubernetes),
            [data-testid="stElementContainer"]:has(.nc-explore-label) {
                display: none !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
        st.markdown('<div class="nc-pending-screen" aria-hidden="true"></div>', unsafe_allow_html=True)
        _render_nc_user_bubble(
            pending_qc["prompt"], now_label(), extra_class="nc-pending-query",
            query_mode="interrogate",
        )
        generation_slot = st.empty()
        with generation_slot.container():
            _render_new_chat_generation_placeholder(
                "interrogate",
                "subject_learning" if pending_qc.get("phase") == "building" else "thinking",
            )
        _render_new_chat_bottom_uib()
        qc_processed = qc_ui.process_pending_qc(
            st.session_state.visitor_id,
            st.session_state.api_base,
            _attach_curriculum_to_new_chat,
        )
        generation_slot.empty()
        if not qc_processed:
            _queue_new_chat_request(pending_qc["prompt"], "interrogate")
        return

    if (
        st.session_state.get("qc_active_id")
        or st.session_state.get("qc_clarification")
    ) and not _session_has_existing_timeline():
        if st.session_state.get("qc_active_id"):
            _render_nc_scroll_controls()
        qc_ui.render_qc(
            st.session_state.visitor_id, st.session_state.api_base,
            _attach_curriculum_to_new_chat,
            _render_nc_user_bubble,
        )
        _render_new_chat_bottom_uib()
        return

    has_new_chat_content = any([
        st.session_state.chat.get("interrogate"),
        st.session_state.chat.get("illustrate"),
        st.session_state.chat_direct_answer,
        bool(st.session_state.chat_answers),
    ])
    pending_new_chat_request = st.session_state._nc_pending_request

    is_new_chat_landing = (
        not st.session_state.nc_started
        and not has_new_chat_content
        and not pending_new_chat_request
    )

    if is_new_chat_landing:
        landing_slot = st.empty()
        with landing_slot.container():
            top_prompt, run, illustrate_run, explore_topic = _render_new_chat_top_uib()
        if (top_prompt.strip() and (run or illustrate_run)) or explore_topic:
            # Remove the entire landing tree, including its CSS, cards and
            # footer, before any synchronous answer or curriculum work.
            landing_slot.empty()
            if illustrate_run:
                _submit_learning_query(top_prompt, "illustrate")
            elif explore_topic:
                _queue_new_chat_request(explore_topic, "interrogate")
            elif run:
                _submit_learning_query(top_prompt, "interrogate")
    elif not pending_new_chat_request:
        active_chat_title = (st.session_state.chat_root_topic or "").strip()
        if st.session_state.chat_branch_answers:
            latest_branch = st.session_state.chat_branch_answers[-1]
            if isinstance(latest_branch, dict):
                active_chat_title = (
                    latest_branch.get("topic")
                    or latest_branch.get("prompt")
                    or active_chat_title
                )
        if not active_chat_title and isinstance(st.session_state.chat_direct_answer, dict):
            active_chat_title = (
                st.session_state.chat_direct_answer.get("prompt")
                or st.session_state.chat.get("topic")
                or ""
            )
        active_chat_title = active_chat_title or "New Chat"

    if has_new_chat_content:
        _render_nc_scroll_controls()

    if (
        not _session_has_existing_root()
        and st.session_state.chat_branch_answers
    ):
        _render_nc_scroll_controls()
        curriculum_turns = [
            item for item in st.session_state.chat_branch_answers
            if isinstance(item, dict) and item.get("kind") == "curriculum"
        ]
        total_curricula = len(curriculum_turns)
        for index, item in enumerate(curriculum_turns):
            curriculum_id = item.get("curriculum_id")
            topic = (
                item.get("topic")
                or item.get("prompt")
                or "Subject learning"
            ).strip()
            if index == total_curricula - 1:
                _render_nc_latest_scroll_target()
            _render_nc_user_bubble(
                topic,
                (item.get("ts") or "").strip(),
                query_mode="interrogate",
            )
            if curriculum_id:
                qc_ui.render_qc(
                    st.session_state.visitor_id,
                    st.session_state.api_base,
                    _attach_curriculum_to_new_chat,
                    _render_nc_user_bubble,
                    include_user_bubble=False,
                    curriculum_id=curriculum_id,
                )
            st.markdown("---")

        if isinstance(pending_qc_continuation, dict):
            _render_pending_qc_continuation(pending_qc_continuation)
        elif isinstance(pending_new_chat_request, dict):
            _render_pending_new_chat_continuation(pending_new_chat_request)
        elif not chat_q:
            _render_nc_scroll_to_latest_once()
            _render_new_chat_bottom_uib()
        return

    if isinstance(pending_new_chat_request, dict) and not has_new_chat_content:
        pending_prompt = (pending_new_chat_request.get("submitted_text") or pending_new_chat_request.get("prompt") or "").strip()
        pending_ts = (pending_new_chat_request.get("ts") or "").strip()
        st.markdown(
            """
            <style>
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_ai),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_quantum),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_cognitive),
            div[data-testid="stHorizontalBlock"]:has(.st-key-nc_explore_kubernetes),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_ai),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_quantum),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_cognitive),
            [data-testid="stElementContainer"]:has(.st-key-nc_explore_kubernetes),
            [data-testid="stElementContainer"]:has(.nc-explore-label) {
                display: none !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="nc-pending-screen" aria-hidden="true"></div>',
            unsafe_allow_html=True,
        )
        if not pending_new_chat_request.get("hide_user_bubble"):
            _render_nc_user_bubble(
                pending_prompt,
                pending_ts,
                extra_class="nc-pending-query",
                query_mode=(pending_new_chat_request.get("action") or "").strip().lower(),
            )

        generation_slot = st.empty()
        with generation_slot.container():
            _render_new_chat_generation_placeholder(
                (pending_new_chat_request.get("action") or "interrogate").strip().lower(),
                (pending_new_chat_request.get("status_mode") or "generating").strip().lower(),
            )

        _render_new_chat_bottom_uib()
        _generate_pending_new_chat_response(generation_slot)
        return

    illustrate_data = st.session_state.chat.get("illustrate")
    if isinstance(illustrate_data, dict) and (illustrate_data.get("illustration_text") or "").strip():
        stream_root_illustration = bool(illustrate_data.get("_stream_pending"))
        _render_nc_user_bubble(
            st.session_state.chat_root_topic or st.session_state.chat.get("topic") or "",
            st.session_state.chat_root_illustrate.get("ts", "") if isinstance(st.session_state.chat_root_illustrate, dict) else "",
            query_mode="illustrate",
        )

        _render_simple_response(
            "root_response_card",
            "### Illustrations\n\n" + (illustrate_data.get("illustration_text") or ""),
            illustrate_data.get("ts") or "",
            stream_response=stream_root_illustration,
            stream_follow=stream_root_illustration,
            topic_profile=_profile_for_response(
                st.session_state.chat_root_topic or st.session_state.chat.get("topic") or "",
                mode_override="illustration",
            ),
        )
        if stream_root_illustration:
            illustrate_data["_stream_pending"] = False
            if isinstance(st.session_state.chat_root_illustrate, dict):
                st.session_state.chat_root_illustrate["_stream_pending"] = False
            _persist_new_chat_session()

        if st.session_state.chat_branch_answers:
            root_has_open_answer_divider = any(
                q in st.session_state.chat_answers
                for q in st.session_state.chat_open_questions
            )
            if not root_has_open_answer_divider:
                st.markdown("---")
            total_branches = len(st.session_state.chat_branch_answers)
            for idx, item in enumerate(st.session_state.chat_branch_answers, start=1):
                kind = (item.get("kind") or "interrogate").strip().lower()
                topic = (item.get("topic") or item.get("prompt") or f"Continued topic {idx}").strip()
                ts = (item.get("ts") or "").strip()

                if idx == total_branches:
                    _render_nc_latest_scroll_target()

                if not item.get("hide_user_topic"):
                    _render_nc_user_bubble(
                        item.get("prompt") or topic,
                        ts,
                        query_mode="interrogate" if kind == "curriculum" else kind,
                    )

                if kind == "illustrate":
                    illustrate_payload = item.get("illustrate") or {}
                    illustration_text = ""
                    if isinstance(illustrate_payload, dict):
                        illustration_text = (illustrate_payload.get("illustration_text") or "").strip()

                    if illustration_text:
                        _render_branch_simple_response(
                            idx - 1,
                            "### Illustrations\n\n" + illustration_text,
                            illustrate_payload.get("ts", ""),
                            stream_response=bool(item.get("_stream_pending")),
                            stream_follow=bool(item.get("_stream_pending")),
                            topic_profile=_profile_for_response(
                                topic,
                                mode_override="illustration",
                            ),
                        )
                        if item.get("_stream_pending"):
                            item["_stream_pending"] = False
                            _persist_new_chat_session()
                    else:
                        st.caption("No illustration generated.")

                elif kind == "curriculum":
                    qc_ui.render_qc(
                        st.session_state.visitor_id,
                        st.session_state.api_base,
                        _attach_curriculum_to_new_chat,
                        _render_nc_user_bubble,
                        include_user_bubble=False,
                        curriculum_id=item.get("curriculum_id"),
                    )

                elif kind == "direct":
                    direct_payload = item.get("direct_answer") or {}
                    raw_answer = (direct_payload.get("text") or "").strip() if isinstance(direct_payload, dict) else ""

                    if raw_answer:
                        clean_answer, embedded_followups = split_answer_and_embedded_followups(raw_answer)
                        show_followups = bool(direct_payload.get("show_followups", True))
                        followups = embedded_followups or (direct_payload.get("followups") or [])
                        _render_branch_simple_response(
                            idx - 1,
                            clean_answer or raw_answer,
                            direct_payload.get("ts") or "",
                            followups if show_followups else None,
                            bool(
                                direct_payload.get("needs_clarification")
                                or direct_payload.get("show_action_buttons")
                            ),
                            (
                                direct_payload.get("response_mode") in {"carm", "conversation"}
                                and not bool(direct_payload.get("needs_clarification"))
                            ),
                            topic_profile=(
                                None
                                if direct_payload.get("suppress_profile")
                                else _profile_for_response(topic, direct_payload)
                            ),
                            compact_profile=(
                                direct_payload.get("response_mode") == "conversation"
                                and not direct_payload.get("suppress_profile")
                            ),
                            clarification_title=direct_payload.get("clarification_title") or "",
                            response_payload=direct_payload,
                        )

                    else:
                        st.caption("No direct answer generated.")

                else:
                    _render_branch_question_map(idx - 1, item)

                st.markdown("---")

        if isinstance(pending_qc_continuation, dict):
            _render_pending_qc_continuation(pending_qc_continuation)
        elif isinstance(pending_new_chat_request, dict):
            _render_pending_new_chat_continuation(pending_new_chat_request)
        elif not chat_q:
            _render_nc_scroll_to_latest_once()
            _render_new_chat_bottom_uib()
        return

    direct_answer = st.session_state.chat_direct_answer
    if isinstance(direct_answer, dict) and (direct_answer.get("text") or "").strip():
        _render_nc_user_bubble(
            direct_answer.get("prompt") or st.session_state.chat.get("topic") or "",
            direct_answer.get("ts") or "",
        )

        raw_answer = (direct_answer.get("text") or "").strip()
        clean_answer, embedded_followups = split_answer_and_embedded_followups(raw_answer)

        show_followups = bool(direct_answer.get("show_followups", True))
        followups = embedded_followups or (direct_answer.get("followups") or [])

        _render_simple_response(
            "root_response_card",
            clean_answer or raw_answer,
            direct_answer.get("ts") or now_label(),
            followups if show_followups else None,
            bool(
                direct_answer.get("needs_clarification")
                or direct_answer.get("show_action_buttons")
            ),
            (
                direct_answer.get("response_mode") in {"carm", "conversation"}
                and not bool(direct_answer.get("needs_clarification"))
            ),
            topic_profile=(
                None
                if direct_answer.get("suppress_profile")
                else _profile_for_response(
                    direct_answer.get("prompt") or st.session_state.chat.get("topic") or "",
                    direct_answer,
                )
            ),
            compact_profile=(
                direct_answer.get("response_mode") == "conversation"
                and not direct_answer.get("suppress_profile")
            ),
            clarification_title=direct_answer.get("clarification_title") or "",
            response_payload=direct_answer,
        )

        # Direct/conversational roots have the same persistent branch timeline
        # as Question Map roots. Render every saved turn instead of showing only
        # the first casual query after a rerun or reload.
        if st.session_state.chat_branch_answers:
            st.markdown("---")
            total_branches = len(st.session_state.chat_branch_answers)
            for idx, item in enumerate(st.session_state.chat_branch_answers, start=1):
                kind = (item.get("kind") or "interrogate").strip().lower()
                topic = (
                    item.get("topic")
                    or item.get("prompt")
                    or f"Continued topic {idx}"
                ).strip()
                ts = (item.get("ts") or "").strip()

                if idx == total_branches:
                    _render_nc_latest_scroll_target()

                if not item.get("hide_user_topic"):
                    _render_nc_user_bubble(
                        item.get("prompt") or topic,
                        ts,
                        query_mode="interrogate" if kind == "curriculum" else kind,
                    )

                if kind == "illustrate":
                    illustrate_payload = item.get("illustrate") or {}
                    illustration_text = (
                        (illustrate_payload.get("illustration_text") or "").strip()
                        if isinstance(illustrate_payload, dict)
                        else ""
                    )
                    if illustration_text:
                        _render_branch_simple_response(
                            idx - 1,
                            "### Illustrations\n\n" + illustration_text,
                            illustrate_payload.get("ts", ""),
                            stream_response=bool(item.get("_stream_pending")),
                            stream_follow=bool(item.get("_stream_pending")),
                            topic_profile=_profile_for_response(
                                topic,
                                mode_override="illustration",
                            ),
                        )
                        if item.get("_stream_pending"):
                            item["_stream_pending"] = False
                            _persist_new_chat_session()
                    else:
                        st.caption("No illustration generated.")
                elif kind == "curriculum":
                    qc_ui.render_qc(
                        st.session_state.visitor_id,
                        st.session_state.api_base,
                        _attach_curriculum_to_new_chat,
                        _render_nc_user_bubble,
                        include_user_bubble=False,
                        curriculum_id=item.get("curriculum_id"),
                    )
                elif kind == "direct":
                    branch_payload = item.get("direct_answer") or {}
                    raw_branch_answer = (
                        (branch_payload.get("text") or "").strip()
                        if isinstance(branch_payload, dict)
                        else ""
                    )
                    if raw_branch_answer:
                        clean_branch_answer, embedded_branch_followups = (
                            split_answer_and_embedded_followups(raw_branch_answer)
                        )
                        branch_followups = embedded_branch_followups or (
                            branch_payload.get("followups") or []
                        )
                        show_branch_followups = bool(
                            branch_payload.get("show_followups", True)
                        )
                        _render_branch_simple_response(
                            idx - 1,
                            clean_branch_answer or raw_branch_answer,
                            branch_payload.get("ts") or ts,
                            branch_followups if show_branch_followups else None,
                            bool(
                                branch_payload.get("needs_clarification")
                                or branch_payload.get("show_action_buttons")
                            ),
                            (
                                branch_payload.get("response_mode")
                                in {"carm", "conversation"}
                                and not bool(branch_payload.get("needs_clarification"))
                            ),
                            topic_profile=(
                                None
                                if branch_payload.get("suppress_profile")
                                else _profile_for_response(topic, branch_payload)
                            ),
                            compact_profile=(
                                branch_payload.get("response_mode") == "conversation"
                                and not branch_payload.get("suppress_profile")
                            ),
                            clarification_title=branch_payload.get("clarification_title") or "",
                            response_payload=branch_payload,
                        )
                    else:
                        st.caption("No direct answer generated.")
                else:
                    _render_branch_question_map(idx - 1, item)

                st.markdown("---")

        is_incomplete = bool(direct_answer.get("incomplete"))

        

        if is_incomplete:
                direct_key = "__chat_direct_answer__"
                st.caption("This response is unfinished. Your received text has been kept.")

                if st.button("Continue response", key="nc_cont_direct_answer"):
                    st.session_state._nc_continue_loading_q = direct_key
                    st.rerun()

                if st.session_state._nc_continue_loading_q == direct_key:
                    st.markdown("⏳ **Continuing...**")

                    previous_text = (direct_answer.get("text") or "").strip()
                    mode = (direct_answer.get("mode") or "focused").strip()
                    prompt = (direct_answer.get("prompt") or "").strip()

                    if previous_text and prompt:
                        try:
                            resp = fetch_study(
                                topic=prompt,
                                mode=mode,
                                continue_mode=True,
                                previous_answer=previous_text,
                            )

                            chunk = normalize_whitespace_for_readability(
                                normalize_mojibake(resp.get("answer", "") or "")
                            ).strip()

                            st.session_state.chat_direct_answer = recover_answer(
                                direct_answer, {**resp, "answer": chunk}
                            )
                            _sync_chat_root_snapshot()
                            _persist_new_chat_session()

                        except Exception:
                            st.error("Could not continue right now. Your answer is unchanged; please try again.")
                        finally:
                            st.session_state._nc_continue_loading_q = None

                        st.rerun()

        if isinstance(pending_qc_continuation, dict):
            _render_pending_qc_continuation(pending_qc_continuation)
        elif isinstance(pending_new_chat_request, dict):
            _render_pending_new_chat_continuation(pending_new_chat_request)
        elif not chat_q:
            _render_nc_scroll_to_latest_once()
            _render_new_chat_bottom_uib()
        return

    data = st.session_state.chat.get("interrogate")
    if isinstance(data, dict) and data.get("categories"):
        _render_nc_user_bubble(
            data.get("submitted_text") or st.session_state.chat_root_topic or st.session_state.chat.get("topic") or "",
            st.session_state.chat_root_interrogate.get("ts", "") if isinstance(st.session_state.chat_root_interrogate, dict) else "",
        )

        



        _render_question_map_response_icon()
        with st.container(border=True, key="root_response_card"):
            root_ts = (
                st.session_state.chat_root_interrogate.get("ts", "")
                if isinstance(st.session_state.chat_root_interrogate, dict)
                else now_label()
            )
            continue_journey: dict[str, Any] = {}
            cats = data.get("categories") or {}

            intro_topic = str(
                st.session_state.chat_root_topic
                or st.session_state.chat.get("topic")
                or ""
            )
            intro = normalize_response_accuracy(
                st.session_state.chat_intro,
                intro_topic,
            )
            if intro:
                learning_paths, intro_without_paths = extract_learning_paths(intro)
                your_question, intro_without_question = extract_your_question(
                    intro_without_paths
                )
                core_explanation, intro_without_core = extract_core_explanation(
                    intro_without_question
                )
                learning_loop, intro_without_loop = extract_learning_loop(
                    intro_without_core
                )
                continue_journey, intro_without_journey = extract_continue_journey(
                    intro_without_loop
                )
                clean_intro, intro_followups = split_answer_and_embedded_followups(
                    intro_without_journey
                )
                profile_rows, intro_body = extract_topic_profile(
                    clean_intro or intro,
                    str(st.session_state.chat_root_topic or st.session_state.chat.get("topic") or ""),
                )
                profile_rows, prerequisites = split_prerequisites(profile_rows)

                render_topic_profile(profile_rows)
                render_nc_prerequisites(prerequisites)
                if intro_body:
                    render_nc_overview_pair(
                        str(st.session_state.chat_root_topic or st.session_state.chat.get("topic") or ""),
                        cats,
                        intro_body,
                        core_explanation,
                    )
                else:
                    render_nc_knowledge_map(
                        str(st.session_state.chat_root_topic or st.session_state.chat.get("topic") or ""),
                        cats,
                    )
                render_nc_your_question(
                    data.get("source_query") or intro_topic, profile_rows, cats,
                )
                render_nc_core_explanation(core_explanation)
                render_nc_learning_loop(learning_loop)

                if learning_paths:
                    render_nc_learning_paths(learning_paths)
                elif intro_followups:
                    render_nc_followup_panel(
                        intro_followups,
                        st.session_state.chat_active_id,
                    )

            ladder = [
                ("Orientation", ["Orientation"]),
                ("Foundations", ["Foundations"]),
                ("Mechanisms", ["Mechanisms"]),
                ("Methods & Tools", ["Methods & Tools"]),
                ("Applications", ["Applications"]),
                ("Pitfalls", ["Pitfalls"]),
                ("Advanced / Future", ["Advanced / Future"]),
            ]

            root_prompt = str(
                st.session_state.chat_root_topic
                or st.session_state.chat.get("topic")
                or ""
            )
            direct_answer_matches = find_direct_answer_matches(root_prompt, cats)
            if direct_answer_matches and (
                "root_qm_section" not in st.session_state
                or st.session_state.get("root_qm_matcher_version")
                != FOCUS_MATCHER_VERSION
            ):
                st.session_state.root_qm_section = direct_answer_matches[0].section
                st.session_state.root_qm_matcher_version = FOCUS_MATCHER_VERSION

            question_map_panel = st.container(
                border=True,
                key="root_question_map_panel",
            )
            with question_map_panel:
                with st.container(
                    horizontal=True,
                    horizontal_alignment="distribute",
                    vertical_alignment="center",
                    gap="small",
                    key="root_qmap_header",
                ):
                    render_nc_section_title(
                        "Question Map",
                        card_class="ini-nc-qmap-marker",
                    )
                    hide_answers = st.toggle(
                        "Hide answers",
                        value=False,
                        key="hide_answers_newchat",
                    )

                root_notice_key = (
                    f"direct_answer_notice_root_{abs(hash(root_prompt))}"
                )
                question_map_content = question_map_panel
                selected_section = st.radio(
                    "Question Map section",
                    [section for section, _ in ladder],
                    horizontal=True,
                    label_visibility="collapsed",
                    key="root_qm_section",
                )
                _render_direct_answer_notice(
                    direct_answer_matches,
                    section_state_key="root_qm_section",
                    notice_key=root_notice_key,
                    dismissed_state_key=f"{root_notice_key}_dismissed",
                )

            for section, cat_keys in ladder:
                qs = []

                for ck in cat_keys:
                    items = cats.get(ck) or []
                    for it in items:
                        q = (it.get("question") or "").strip()
                        if q and q not in qs:
                            qs.append(q)

                if not qs:
                    continue

                open_section = section == selected_section
                if open_section:
                    for q in qs:
                        visited = q in st.session_state.chat_visited_questions
                        is_open = q in st.session_state.chat_open_questions

                        button_label = f"✓ {q}" if visited else q

                        direct_answer_match = next(
                            (
                                match
                                for match in direct_answer_matches
                                if q == match.question
                            ),
                            None,
                        )
                        if direct_answer_match:
                            with question_map_content:
                                with st.container(
                                    key=f"direct_answer_qmap_root_{section}_{abs(hash(q))}",
                                ):
                                    st.markdown(
                                        '<div class="ini-qmap-direct-answer-label">'
                                        f'Direct answer {direct_answer_match.part_index} of '
                                        f'{direct_answer_match.total_parts}</div>',
                                        unsafe_allow_html=True,
                                    )
                                    question_clicked = st.button(
                                        button_label,
                                        key=f"q_{section}_{q}",
                                        type="secondary",
                                    )
                        else:
                            question_clicked = question_map_content.button(
                                button_label,
                                key=f"q_{section}_{q}",
                                type="secondary",
                            )

                        if question_clicked:
                            st.session_state.chat_visited_questions.add(q)

                            if is_open:
                                st.session_state.chat_open_questions.discard(q)
                                _sync_chat_root_snapshot()
                                _persist_new_chat_session()
                                st.rerun()

                            if q in st.session_state.chat_answers:
                                st.session_state.chat_open_questions.add(q)
                                _sync_chat_root_snapshot()
                                _persist_new_chat_session()
                                st.rerun()

                            try:
                                with question_map_content:
                                    with st.spinner("Generating details... please wait."):
                                        resp = fetch_study(q, mode="focused")
                                        answer = normalize_whitespace_for_readability(
                                            normalize_mojibake(resp.get("answer", "") or "")
                                        ).strip() or "No answer generated."

                                        followups = resp.get("followups") or []

                                        st.session_state.chat_answers[q] = {
                                            "text": answer,
                                            "incomplete": bool(resp.get("incomplete")),
                                            "stop_reason": resp.get("stop_reason") or None,
                                            "prompt": q,
                                            "mode": "deep",
                                        }
                                        st.session_state.chat_followups[q] = followups
                                        st.session_state.chat_open_questions.add(q)
                                        _sync_chat_root_snapshot()
                                        _persist_new_chat_session()

                                st.rerun()

                            except Exception as e:
                                question_map_content.error(f"Error calling /study/ai: {e}")

                        if q in st.session_state.chat_open_questions and not hide_answers:
                            answer_obj = st.session_state.chat_answers.get(q, {})
                            raw_answer = ""

                            if isinstance(answer_obj, dict):
                                raw_answer = (answer_obj.get("text") or "").strip()
                            else:
                                raw_answer = str(answer_obj or "").strip()

                            if raw_answer:
                                clean_answer, embedded_followups = split_answer_and_embedded_followups(raw_answer)

                                followups = embedded_followups or st.session_state.chat_followups.get(q, [])
                                with question_map_content:
                                    _render_nc_ai_bubble(
                                        "#### Answer\n\n" + (clean_answer or raw_answer),
                                        "",
                                        answer_card_key=f"qmap_answer_card_{abs(hash(f'root:{section}:{q}'))}",
                                    )
                                    if followups:
                                        render_nc_section_title("Suggested Follow-ups")
                                        render_followup_links(
                                            "chat",
                                            followups,
                                            st.session_state.chat_active_id,
                                            target="_blank",
                                        )

                                is_incomplete = False
                                if isinstance(answer_obj, dict):
                                    is_incomplete = bool(answer_obj.get("incomplete"))

                                if is_incomplete:
                                    st.caption("This response is unfinished. Your received text has been kept.")
                                    if st.button("Continue response", key=f"nc_cont_{section}_{q}"):
                                        st.session_state._nc_continue_loading_q = q
                                        st.rerun()

                                    if st.session_state._nc_continue_loading_q == q:
                                        st.markdown("⏳ **Continuing...**")

                                        answer_obj = st.session_state.chat_answers.get(q, {})
                                        if isinstance(answer_obj, dict):
                                            previous_text = (answer_obj.get("text") or "").strip()
                                            mode = (answer_obj.get("mode") or "deep").strip()
                                        else:
                                            previous_text = str(answer_obj or "").strip()
                                            mode = "deep"

                                        if previous_text:
                                            try:
                                                resp = fetch_study(
                                                    topic=q,
                                                    mode=mode,
                                                    continue_mode=True,
                                                    previous_answer=previous_text,
                                                )

                                                chunk = normalize_whitespace_for_readability(
                                                    normalize_mojibake(resp.get("answer", "") or "")
                                                ).strip()

                                                st.session_state.chat_answers[q] = recover_answer(
                                                    answer_obj, {**resp, "answer": chunk}
                                                )

                                                if resp.get("followups"):
                                                    st.session_state.chat_followups[q] = resp.get("followups") or []

                                                _sync_chat_root_snapshot()
                                                _persist_new_chat_session()

                                            except Exception:
                                                st.error("Could not continue right now. Your answer is unchanged; please try again.")

                                            finally:
                                                st.session_state._nc_continue_loading_q = None

                                            st.rerun()

                                question_map_panel.markdown("---")

            render_nc_continue_journey(continue_journey)
            st.markdown(
                f"<div style='margin-top:14px; text-align:right; color:#64748b; font-size:11px;'>{root_ts}</div>",
                unsafe_allow_html=True,
            )
        



                    

        if st.session_state.chat_branch_answers:
            st.markdown("---")
            total_branches = len(st.session_state.chat_branch_answers)
            for idx, item in enumerate(st.session_state.chat_branch_answers, start=1):
                kind = (item.get("kind") or "interrogate").strip().lower()
                topic = (item.get("topic") or item.get("prompt") or f"Continued topic {idx}").strip()
                ts = (item.get("ts") or "").strip()

                if idx == total_branches:
                    _render_nc_latest_scroll_target()

                if not item.get("hide_user_topic"):
                    _render_nc_user_bubble(
                        item.get("prompt") or topic,
                        ts,
                        query_mode="interrogate" if kind == "curriculum" else kind,
                    )

                if kind == "illustrate":
                    illustrate_payload = item.get("illustrate") or {}
                    illustration_text = ""
                    if isinstance(illustrate_payload, dict):
                        illustration_text = (illustrate_payload.get("illustration_text") or "").strip()

                    if illustration_text:
                        _render_branch_simple_response(
                            idx - 1,
                            "### Illustrations\n\n" + illustration_text,
                            item.get("ts") or "",
                            stream_response=bool(item.get("_stream_pending")),
                            stream_follow=bool(item.get("_stream_pending")),
                            topic_profile=_profile_for_response(
                                topic,
                                mode_override="illustration",
                            ),
                        )
                        if item.get("_stream_pending"):
                            item["_stream_pending"] = False
                            _persist_new_chat_session()
                    else:
                        st.caption("No illustration generated.")

                elif kind == "curriculum":
                    qc_ui.render_qc(
                        st.session_state.visitor_id,
                        st.session_state.api_base,
                        _attach_curriculum_to_new_chat,
                        _render_nc_user_bubble,
                        include_user_bubble=False,
                        curriculum_id=item.get("curriculum_id"),
                    )

                elif kind == "direct":
                    direct_payload = item.get("direct_answer") or {}
                    raw_answer = (direct_payload.get("text") or "").strip() if isinstance(direct_payload, dict) else ""


                    if raw_answer:
                        clean_answer, embedded_followups = split_answer_and_embedded_followups(raw_answer)
                        show_followups = bool(direct_payload.get("show_followups", True))
                        followups = embedded_followups or (direct_payload.get("followups") or [])
                        _render_branch_simple_response(
                            idx - 1,
                            clean_answer or raw_answer,
                            direct_payload.get("ts") or "",
                            followups if show_followups else None,
                            topic_profile=(
                                None
                                if direct_payload.get("suppress_profile")
                                else _profile_for_response(topic, direct_payload)
                            ),
                            compact_profile=(
                                direct_payload.get("response_mode") == "conversation"
                                and not direct_payload.get("suppress_profile")
                            ),
                            clarification_title=direct_payload.get("clarification_title") or "",
                            response_payload=direct_payload,
                        )
                    else:
                        st.caption("No direct answer generated.")

                
                        

                else:
                    _render_branch_question_map(idx - 1, item)

                st.markdown("---")

        if isinstance(pending_qc_continuation, dict):
            _render_pending_qc_continuation(pending_qc_continuation)
        elif isinstance(pending_new_chat_request, dict):
            _render_pending_new_chat_continuation(pending_new_chat_request)
        else:
            _render_nc_scroll_to_latest_once()
            _render_new_chat_bottom_uib()
        return


def _continue_one_chunk(sess: Dict[str, Any], msg_id: str) -> None:
    idx = None
    for i, m in enumerate(sess["messages"]):
        if m.get("id") == msg_id:
            idx = i
            break
    if idx is None:
        return

    m = sess["messages"][idx]
    if m.get("role") != "assistant":
        return

    prompt = (m.get("prompt") or "").strip()
    mode = (m.get("mode") or "deep").strip()

    if not prompt:
        m["incomplete"] = False
        m["stop_reason"] = None
        return

    prior_answer = continuation_context(sess.get("messages", []), msg_id)
    resp = fetch_study(
        topic=prompt,
        mode=mode,
        continue_mode=True,
        previous_answer=prior_answer or (m.get("text") or ""),
    )

    chunk_raw = normalize_mojibake(resp.get("answer", "") or "")
    chunk = normalize_whitespace_for_readability(chunk_raw).strip()

    if not chunk:
        m["incomplete"] = False
        m["stop_reason"] = None
        m["ts"] = now_label()
        return

    root_id = m.get("continued_root") or m.get("id")
    root = next(
        (
            candidate
            for candidate in sess["messages"]
            if candidate.get("role") == "assistant"
            and candidate.get("id") == root_id
        ),
        m,
    )
    existing = (root.get("text") or "").rstrip()
    root["text"] = f"{existing}\n\n{chunk}".strip()
    root["incomplete"] = bool(resp.get("incomplete"))
    root["stop_reason"] = resp.get("stop_reason") or None
    root["ts"] = now_label()
    if not root["incomplete"]:
        root["followups"] = resp.get("followups") or []

    if m is not root:
        m["incomplete"] = False
        m["stop_reason"] = None

    _persist_learning_session(st.session_state.learning_active_id, sess)


def _mode_hint_text(mode: str) -> str:
    m = (mode or "deep").lower()
    if m == "high":
        return "Overview"
    if m in {"quiz", "quiz_grade"}:
        return "Quiz"
    return "Deep (default)"


def _request_chat_top_enter_submit() -> None:
    st.session_state.chat_top_enter_submit = True

def _request_chat_bottom_enter_submit() -> None:
    st.session_state.chat_bottom_enter_submit = True


def _is_typed_continue_intent(user_text: str) -> bool:
    t = (user_text or "").strip().lower()
    if not t:
        return False
    t = re.sub(r"\s+", " ", t)

    intents = {
        "continue", "cont", "go ahead", "go on", "carry on", "next", "more",
        "yes", "y", "yeah", "yep", "ok", "okay", "sure", "pls continue",
        "please continue", "see more", "show more"
    }
    return t in intents


def _find_last_incomplete_assistant_id(sess: Dict[str, Any]) -> Optional[str]:
    for m in reversed(sess.get("messages", [])):
        if m.get("role") == "assistant" and needs_continue_flag(m):
            return m.get("id")
    return None


def _typed_continue_should_fire(sess: Dict[str, Any], user_text: str) -> bool:
    if not _is_typed_continue_intent(user_text):
        return False
    return _find_last_incomplete_assistant_id(sess) is not None


def _queue_learning_request(
    sess: Dict[str, Any],
    prompt: str,
    mode: str,
    *,
    display_prompt: Optional[str] = None,
    fetch_full: bool = False,
) -> bool:
    prompt = (prompt or "").strip()
    mode = (mode or "deep").strip().lower()
    if mode not in {"deep", "high", "quiz"}:
        mode = "deep"

    if (
        not prompt
        or st.session_state._mnl_pending_request
        or st.session_state._mnl_generating
    ):
        return False

    routed = resolve_learning_submission(sess.get("messages", []), prompt, mode)
    request_mode = str(routed.get("mode") or mode)
    display_mode = str(routed.get("display_mode") or mode)

    if _typed_continue_should_fire(sess, prompt):
        sess["messages"].append(
            {"id": new_msg_id("u"), "role": "user", "text": prompt, "ts": now_label(), "mode_label": mode_label(mode)}
        )

        target_id = _find_last_incomplete_assistant_id(sess)
        if target_id:
            st.session_state._mnl_continue_loading_id = target_id

        st.session_state.uib_text = ""
        _persist_learning_session(st.session_state.learning_active_id, sess)
        return True

    sess["messages"].append(
        {
            "id": new_msg_id("u"),
            "role": "user",
            "text": (display_prompt or prompt).strip(),
            "ts": now_label(),
            "mode_label": mode_label(display_mode),
        }
    )
    sess["last_prompt"] = (display_prompt or prompt).strip()
    st.session_state.uib_text = ""
    st.session_state._mnl_pending_request = {
        "prompt": prompt,
        "mode": request_mode,
        "previous_answer": routed.get("previous_answer") or "",
        "quiz_root_id": routed.get("quiz_root_id"),
        "fetch_full": bool(fetch_full),
    }
    _persist_learning_session(st.session_state.learning_active_id, sess)
    return True


def _consume_requested_learning_send(sess: Dict[str, Any]) -> None:
    payload = st.session_state._mnl_send_payload
    if not isinstance(payload, dict):
        return

    st.session_state._mnl_send_payload = None
    _queue_learning_request(
        sess,
        payload.get("prompt") or "",
        payload.get("mode") or "deep",
    )


def _render_learning_assistant_label() -> None:
    st.markdown(
        """
        <div class="mnl-assistant-label">
          <span class="mnl-assistant-mark">InI</span>
          <span>InI Tutor</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _generate_pending_learning_response(
    sess: Dict[str, Any],
    generation_slot: Any,
) -> None:
    pending = st.session_state._mnl_pending_request
    if not isinstance(pending, dict) or st.session_state._mnl_generating:
        return

    prompt = (pending.get("prompt") or "").strip()
    mode = (pending.get("mode") or "deep").strip().lower()
    previous_answer = (pending.get("previous_answer") or "").strip()
    fetch_full = bool(pending.get("fetch_full"))
    st.session_state._mnl_generating = True

    try:
        with generation_slot.container():
            with st.container(key="mnl_generation"):
                _render_learning_assistant_label()
                with st.spinner("Generating answer... may take some time."):
                    if fetch_full:
                        resp = fetch_study_full(prompt, mode=mode)
                    else:
                        resp = fetch_study(
                            prompt,
                            mode=mode,
                            previous_answer=previous_answer or None,
                        )

            answer = normalize_whitespace_for_readability(normalize_mojibake(resp.get("answer", "") or "")) or "No answer generated."
            followups = resp.get("followups") or []
            sess["messages"].append(
                {
                    "id": new_msg_id("a"),
                    "role": "assistant",
                    "text": answer,
                    "ts": now_label(),
                    "incomplete": bool(resp.get("incomplete")),
                    "stop_reason": resp.get("stop_reason") or None,
                    "prompt": prompt,
                    "mode": mode,
                    "quiz_root_id": pending.get("quiz_root_id"),
                    "response_id": resp.get("response_id"),
                    "continue_token": resp.get("continue_token"),
                    "followups": followups,
                }
            )
    except Exception as e:
        sess["messages"].append({"id": new_msg_id("e"), "role": "assistant", "text": f"Error calling API: {e}", "ts": now_label()})
    finally:
        st.session_state._mnl_pending_request = None
        st.session_state._mnl_generating = False
        _persist_learning_session(st.session_state.learning_active_id, sess)

    st.rerun()


def _render_user_mode_hint(mode_lbl: str) -> None:
    active = (mode_lbl or "Deep").strip()
    lines = [
        ("➤", "Deep (default)"),
        ("◎", "Overview"),
        ("?", "Quiz"),
    ]
    for ico, label in lines:
        if label.startswith(active):
            st.caption(f"**{ico} {label}**")
        else:
            st.caption(f"{ico} {label}")


def _render_my_learning_styles() -> None:
    st.markdown(
        """
        <style>
        [data-testid="stMainBlockContainer"]:has(.mnl-page-marker) {
          width: 100%;
          max-width: 1280px;
          margin-left: auto;
          margin-right: auto;
          padding-top: 1.8rem;
          padding-bottom: 2rem;
        }
        [data-testid="stMainBlockContainer"]:has(.mnl-empty-spacer) {
          max-width: none;
        }
        [data-testid="stMainBlockContainer"]:has(.mnl-empty-spacer) .mnl-header {
          width: min(100%, 840px);
        }
        [data-testid="stVerticalBlock"]:has(.mnl-page-marker) {
          min-height: calc(100vh - 64px);
        }
        .mnl-page-marker { display: none; }
        .mnl-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 18px;
          margin-bottom: 0;
        }
        .mnl-title {
          color: #111827;
          font-size: 32px;
          font-weight: 780;
          line-height: 1.15;
        }
        .mnl-status {
          display: inline-flex;
          align-items: center;
          gap: 8px;
          color: #92400e;
          font-size: 13px;
          font-weight: 650;
          white-space: nowrap;
        }
        .mnl-status::before {
          width: 8px;
          height: 8px;
          border-radius: 50%;
          background: #f59e0b;
          content: "";
        }
        .mnl-mode-label {
          margin-bottom: 7px;
          color: #6b7280;
          font-size: 12px;
          font-weight: 650;
          text-transform: uppercase;
        }
        div[data-testid="stHorizontalBlock"]:has(.st-key-mnl_mode_deep) {
          width: min(100%, 520px);
          gap: 4px;
          flex-wrap: nowrap;
          padding: 4px;
          border: 1px solid #dfe3e8;
          border-radius: 7px;
          background: #f4f6f7;
        }
        div[data-testid="stHorizontalBlock"]:has(.st-key-mnl_mode_deep)
        > div[data-testid="stColumn"] {
          width: 0 !important;
          min-width: 0 !important;
          flex: 1 1 0 !important;
        }
        .st-key-mnl_mode_deep button,
        .st-key-mnl_mode_overview button,
        .st-key-mnl_mode_quiz button {
          min-width: 0 !important;
          height: 38px;
          border: 0 !important;
          border-radius: 5px !important;
          box-shadow: none !important;
          font-weight: 650 !important;
        }
        .st-key-mnl_mode_deep button[kind="secondary"],
        .st-key-mnl_mode_overview button[kind="secondary"],
        .st-key-mnl_mode_quiz button[kind="secondary"] {
          color: #4b5563 !important;
          background: transparent !important;
        }
        .st-key-mnl_mode_deep button[kind="primary"],
        .st-key-mnl_mode_overview button[kind="primary"],
        .st-key-mnl_mode_quiz button[kind="primary"] {
          color: #ffffff !important;
          background: #087f7b !important;
        }
        .mnl-divider {
          height: 1px;
          margin: 18px 0 26px;
          background: #e5e7eb;
        }
        .mnl-assistant-label {
          display: flex;
          align-items: center;
          gap: 9px;
          margin: 0 0 13px;
          color: #374151;
          font-size: 13px;
          font-weight: 700;
        }
        .mnl-assistant-mark {
          display: inline-flex;
          width: 29px;
          height: 29px;
          align-items: center;
          justify-content: center;
          border-radius: 50%;
          color: #ffffff;
          background: #087f7b;
          font-size: 11px;
        }
        .mnl-mode-tag {
          display: inline-block;
          margin-top: 9px;
          color: #4f625e;
          font-size: 11px;
          font-weight: 650;
        }
        [class*="st-key-mnl_user_"] {
          width: min(72%, 680px);
          margin-left: auto;
          margin-bottom: 18px;
          padding: 15px 17px 11px;
          border: 1px solid #d8e4e1;
          border-radius: 8px;
          background: #f2f7f6;
          box-shadow: 0 3px 12px rgba(15, 23, 42, 0.05);
        }
        [class*="st-key-mnl_user_"] p {
          margin-bottom: 0;
          line-height: 1.5;
        }
        [class*="st-key-mnl_assistant_"],
        .st-key-mnl_generation {
          width: min(calc(92% + 12px), 912px);
          margin-right: auto;
          margin-bottom: 22px;
          padding: 17px 19px 13px;
          border: 1px solid #e1e6e5;
          border-radius: 8px;
          background: #ffffff;
          box-shadow: 0 4px 16px rgba(15, 23, 42, 0.055);
          transform: translateX(-12px);
        }
        [class*="st-key-mnl_assistant_"] p,
        [class*="st-key-mnl_assistant_"] li {
          line-height: 1.55;
        }
        @media (min-width: 1200px) {
          [data-testid="stAppViewContainer"]:has(
            [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
          ) [class*="st-key-mnl_assistant_"],
          [data-testid="stAppViewContainer"]:has(
            [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
          ) .st-key-mnl_generation {
            --mnl-left-extension:
              clamp(12px, calc(38vw - 486px), 240px);
            width:
              min(calc(92% + var(--mnl-left-extension)), 1152px);
            transform:
              translateX(calc(0px - var(--mnl-left-extension)));
          }
        }
        .mnl-message-time {
          margin-top: 10px;
          color: #73807d;
          font-size: 11px;
          line-height: 1.25;
          text-align: right;
        }
        [class*="st-key-mnl_user_"]
        [data-testid="stMarkdownContainer"]:has(.mnl-message-time),
        [class*="st-key-mnl_assistant_"]
        [data-testid="stMarkdownContainer"]:has(.mnl-message-time) {
          margin-bottom: 0 !important;
        }
        .st-key-mnl_generation {
          min-height: 92px;
        }
        .st-key-mnl_generation [data-testid="stSpinner"] {
          margin-top: 3px;
          color: #52606d;
        }
        .mnl-empty-spacer {
          height: clamp(150px, calc(50vh - 125px), 320px);
        }
        [data-testid="stElementContainer"]:has(.mnl-active-spacer) {
          min-height: 44px;
          flex: 1 1 auto;
        }
        .mnl-active-spacer { height: 100%; }
        [data-testid="stMainBlockContainer"]:has(.mnl-page-marker) {
          padding-bottom: 7.5rem;
        }
        [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)::after {
          position: fixed;
          z-index: 40;
          right: 0;
          bottom: 0;
          left: 0;
          height: 96px;
          background: #ffffff;
          content: "";
          pointer-events: none;
        }
        [data-testid="stAppViewContainer"]:has(
          [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
        ) [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)::after {
          left: 256px;
        }
        [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)
        [data-testid="stForm"]:has(input[aria-label="MNL_PROMPT"]) {
          position: fixed;
          z-index: 50;
          bottom: 18px;
          left: 50%;
          width: min(1110px, calc(100vw - 32px));
          height: auto !important;
          transform: translateX(-50%);
        }
        [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)
        [data-testid="stForm"]:has(input[aria-label="MNL_PROMPT"])
        > [data-testid="stVerticalBlock"] {
          height: auto !important;
          flex: 0 0 auto !important;
        }
        [data-testid="stAppViewContainer"]:has(
          [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
        ) [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)
        [data-testid="stForm"]:has(input[aria-label="MNL_PROMPT"]) {
          left: calc(50% + 128px);
          width: min(1110px, calc(100vw - 288px));
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"]) {
          width: min(100%, 920px);
          align-items: center;
          gap: 10px;
          flex-wrap: nowrap;
          margin-inline: auto;
          padding: 7px 8px 7px 17px;
          border: 1px solid #cfd5da;
          border-radius: 999px;
          background: #ffffff;
          box-shadow: 0 7px 22px rgba(17, 24, 39, 0.08);
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"] {
          min-width: 0 !important;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:first-child {
          width: auto !important;
          flex: 1 1 0 !important;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:nth-child(n+2) {
          width: 44px !important;
          flex: 0 0 44px !important;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:nth-child(1) { order: 1; }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:nth-child(2) { order: 4; }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:nth-child(3) { order: 2; }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:nth-child(4) { order: 3; }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        [data-testid="stTextInput"],
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        [data-testid="stTextInputRootElement"] {
          border: 0 !important;
          background: transparent !important;
          box-shadow: none !important;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        [data-testid="stTextInputRootElement"] > div {
          border: 0 !important;
          background: transparent !important;
          box-shadow: none !important;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"]) input,
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"]) input:focus,
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"]) input:active {
          min-height: 43px;
          padding: 0 !important;
          color: #111827;
          outline: none !important;
          background-color: transparent !important;
          background-image: none !important;
          box-shadow: none !important;
          caret-color: #087f7b;
        }
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        input:-webkit-autofill,
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        input:-webkit-autofill:hover,
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        input:-webkit-autofill:focus {
          -webkit-text-fill-color: #111827 !important;
          -webkit-box-shadow: 0 0 0 1000px #ffffff inset !important;
          box-shadow: 0 0 0 1000px #ffffff inset !important;
        }
        .st-key-mnl_quiz button,
        .st-key-mnl_overview button,
        .st-key-mnl_send button {
          width: 44px !important;
          min-width: 44px !important;
          height: 44px !important;
          padding: 0 !important;
          border: 1px solid #cbd2d8 !important;
          border-radius: 50% !important;
          font-size: 18px !important;
          line-height: 1 !important;
          box-shadow: 0 2px 7px rgba(15, 23, 42, 0.07) !important;
          transition: transform 120ms ease, border-color 120ms ease,
            background 120ms ease, box-shadow 120ms ease;
        }
        .st-key-mnl_quiz button:hover,
        .st-key-mnl_overview button:hover,
        div[data-testid="stHorizontalBlock"]:has(input[aria-label="MNL_PROMPT"])
        > div[data-testid="stColumn"]:has(.st-key-mnl_attach) {
          order: -1;
          flex: 0 0 36px !important;
        }
        .st-key-mnl_attach button {
          border: none !important;
          border-radius: 50%;
          width: 36px;
          height: 36px;
          padding: 0;
          background: transparent;
          color: #23272e;
        }
        .st-key-mnl_attach button p { font-size: 25px !important; line-height: 1; }
        .st-key-mnl_attach button:hover { background: #f2f3f5; }
        .st-key-mnl_send button:hover {
          transform: translateY(-1px);
          border-color: #8ca7a1 !important;
          box-shadow: 0 4px 10px rgba(15, 23, 42, 0.1) !important;
        }
        .st-key-mnl_quiz button:disabled,
        .st-key-mnl_overview button:disabled,
        .st-key-mnl_send button:disabled {
          transform: none;
          box-shadow: none !important;
        }
        .st-key-mnl_quiz button,
        .st-key-mnl_overview button {
          position: relative;
          font-size: 0 !important;
        }
        .st-key-mnl_quiz button p,
        .st-key-mnl_overview button p {
          position: absolute !important;
          width: 1px !important;
          height: 1px !important;
          padding: 0 !important;
          margin: -1px !important;
          overflow: hidden !important;
          clip: rect(0, 0, 0, 0) !important;
          white-space: nowrap !important;
        }
        .st-key-mnl_quiz button::before,
        .st-key-mnl_overview button::before {
          position: absolute;
          top: 50%;
          left: 50%;
          width: 22px;
          height: 22px;
          display: block;
          background: currentColor;
          content: "";
          transform: translate(-50%, -50%);
          -webkit-mask-position: center;
          -webkit-mask-repeat: no-repeat;
          -webkit-mask-size: contain;
          mask-position: center;
          mask-repeat: no-repeat;
          mask-size: contain;
        }
        .st-key-mnl_quiz button::before {
          -webkit-mask-image: url("data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20stroke='black'%20stroke-width='1.8'%20stroke-linecap='round'%20stroke-linejoin='round'%3E%3Cpath%20d='m3%207%202%202%204-4'/%3E%3Cpath%20d='M13%206h8'/%3E%3Cpath%20d='m3%2017%202%202%204-4'/%3E%3Cpath%20d='M13%2018h8'/%3E%3Cpath%20d='M13%2012h8'/%3E%3C/svg%3E");
          mask-image: url("data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20stroke='black'%20stroke-width='1.8'%20stroke-linecap='round'%20stroke-linejoin='round'%3E%3Cpath%20d='m3%207%202%202%204-4'/%3E%3Cpath%20d='M13%206h8'/%3E%3Cpath%20d='m3%2017%202%202%204-4'/%3E%3Cpath%20d='M13%2018h8'/%3E%3Cpath%20d='M13%2012h8'/%3E%3C/svg%3E");
        }
        .st-key-mnl_overview button::before {
          -webkit-mask-image: url("data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20stroke='black'%20stroke-width='1.8'%20stroke-linecap='round'%20stroke-linejoin='round'%3E%3Cpath%20d='m12.83%202.18a2%202%200%200%200-1.66%200L2.6%206.08a1%201%200%200%200%200%201.83l8.58%203.91a2%202%200%200%200%201.66%200l8.58-3.9a1%201%200%200%200%200-1.83z'/%3E%3Cpath%20d='m22%2012.5-9.17%204.17a2%202%200%200%201-1.66%200L2%2012.5'/%3E%3Cpath%20d='m22%2017.5-9.17%204.17a2%202%200%200%201-1.66%200L2%2017.5'/%3E%3C/svg%3E");
          mask-image: url("data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20stroke='black'%20stroke-width='1.8'%20stroke-linecap='round'%20stroke-linejoin='round'%3E%3Cpath%20d='m12.83%202.18a2%202%200%200%200-1.66%200L2.6%206.08a1%201%200%200%200%200%201.83l8.58%203.91a2%202%200%200%200%201.66%200l8.58-3.9a1%201%200%200%200%200-1.83z'/%3E%3Cpath%20d='m22%2012.5-9.17%204.17a2%202%200%200%201-1.66%200L2%2012.5'/%3E%3Cpath%20d='m22%2017.5-9.17%204.17a2%202%200%200%201-1.66%200L2%2017.5'/%3E%3C/svg%3E");
        }
        .st-key-mnl_send [aria-label="Shortcut Enter"] {
          display: none !important;
        }
        .st-key-mnl_quiz button[kind^="secondary"],
        .st-key-mnl_overview button[kind^="secondary"],
        .st-key-mnl_send button[kind^="secondary"] {
          color: #374151 !important;
          background: #ffffff !important;
        }
        .st-key-mnl_quiz button[kind^="primary"],
        .st-key-mnl_overview button[kind^="primary"],
        .st-key-mnl_send button[kind^="primary"] {
          color: #ffffff !important;
          border-color: #087f7b !important;
          background: #087f7b !important;
        }
        .st-key-mnl_send button[kind^="primary"] {
          border-color: #f51b3f !important;
          background: #f51b3f !important;
        }
        .st-key-mnl_quiz button,
        .st-key-mnl_overview button,
        .st-key-mnl_quiz button[kind^="secondary"],
        .st-key-mnl_overview button[kind^="secondary"] {
          color: #34433f !important;
          border-color: transparent !important;
          background: transparent !important;
          box-shadow: none !important;
        }
        .st-key-mnl_quiz button:hover,
        .st-key-mnl_overview button:hover {
          color: #087f7b !important;
          border-color: transparent !important;
          background: #edf6f4 !important;
          box-shadow: none !important;
          transform: none;
        }
        .st-key-mnl_quiz button[kind^="primary"],
        .st-key-mnl_overview button[kind^="primary"] {
          color: #087f7b !important;
          border-color: transparent !important;
          background: #dff1ed !important;
          box-shadow: none !important;
        }
        @media (max-width: 700px) {
          [data-testid="stMainBlockContainer"]:has(.mnl-page-marker) { padding-top: 1.1rem; }
          [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)
          [data-testid="stForm"]:has(input[aria-label="MNL_PROMPT"]),
          [data-testid="stAppViewContainer"]:has(
            [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
          ) [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)
          [data-testid="stForm"]:has(input[aria-label="MNL_PROMPT"]) {
            bottom: 10px;
            left: 50%;
            width: calc(100vw - 20px);
          }
          [data-testid="stAppViewContainer"]:has(
            [data-testid="stSidebar"]:is([aria-expanded="true"], [data-collapsed="false"])
          ) [data-testid="stMainBlockContainer"]:has(.mnl-active-spacer)::after {
            left: 0;
          }
          .mnl-header {
            align-items: flex-start;
            flex-direction: column;
            gap: 7px;
          }
          .mnl-title { font-size: 27px; }
          [class*="st-key-mnl_user_"] {
            width: 92%;
          }
          [class*="st-key-mnl_assistant_"],
          .st-key-mnl_generation {
            width: 100%;
            transform: none;
          }
          .mnl-empty-spacer { height: 120px; }
        }
        </style>
        <div class="mnl-page-marker"></div>
        """,
        unsafe_allow_html=True,
    )


def _render_learning_mode_tag(mode_lbl: str) -> None:
    active = (mode_lbl or "Deep").strip()
    if active not in {"Deep", "Overview", "Quiz"}:
        active = "Deep"
    st.markdown(
        f'<span class="mnl-mode-tag">{active} mode</span>',
        unsafe_allow_html=True,
    )


def _set_learning_mode(mode: str) -> None:
    st.session_state.uib_mode = mode
    st.rerun()


def page_my_new_learning() -> None:
    _render_my_learning_styles()
    if PDF_TRIAL:
        if pdf_learning.render(st.session_state.visitor_id):
            _learning_composer(True)
            return
    else:
        _learning_placeholder()

    _learning_workspace()


def _learning_placeholder():
    st.markdown(
        """
        <div class="mnl-header">
          <div class="mnl-title">My New Learning</div>
          <div class="mnl-status">Not available</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.info(
        "My New Learning has not entered development yet and is not ready for testing.",
        icon=":material/construction:",
    )
    st.caption("Please use New Chat for the currently available experience.")

def _learning_workspace():
    sid = ensure_learning_session()
    sess = st.session_state.learning_sessions[sid]

    if "learn_seed_done" not in st.session_state:
        st.session_state.learn_seed_done = ""

    if MNL_AVAILABLE and learn_q and st.session_state.learn_seed_done != learn_q:
        resolved_learn_q = normalize_clicked_followup_prompt(learn_q)
        if _queue_learning_request(
            sess,
            resolved_learn_q,
            "deep",
            display_prompt=learn_q,
            fetch_full=True,
        ):
            st.session_state.learn_seed_done = learn_q

    if MNL_AVAILABLE:
        _consume_requested_learning_send(sess)

    last_incomplete_id = None
    for mm in reversed(sess.get("messages", [])):
        if mm.get("role") == "assistant" and needs_continue_flag(mm):
            last_incomplete_id = mm.get("id")
            break

    for message_index, msg in enumerate(sess["messages"]):
        role = msg.get("role", "assistant")
        ts = msg.get("ts") or ""
        text = normalize_whitespace_for_readability(
            normalize_mojibake(msg.get("text", "") or "")
        )
        message_id = msg.get("id") or f"legacy_{message_index}"

        if role == "user":
            with st.container(key=f"mnl_user_{message_id}"):
                st.markdown(text)
                _render_learning_mode_tag(msg.get("mode_label") or "Deep")
                if ts:
                    st.markdown(
                        f'<div class="mnl-message-time">{ts}</div>',
                        unsafe_allow_html=True,
                    )

        else:
            if (msg.get("text") or "").lstrip().startswith("**Continued (Part "):
                st.markdown("---")

            with st.container(key=f"mnl_assistant_{message_id}"):
                _render_learning_assistant_label()

                clean_answer, embedded_followups = split_answer_and_embedded_followups(text)
                st.markdown(clean_answer or text)

                followups = embedded_followups or (msg.get("followups") or [])
                if followups:
                    st.markdown("#### Suggested follow-ups")
                    render_followup_links(
                        "learn",
                        followups,
                        st.session_state.learning_active_id,
                        target="_self",
                    )

                if needs_continue_flag(msg) and (msg.get("id") == last_incomplete_id):
                    msg_id = msg.get("id")

                    if st.button(
                        "Continue",
                        key=f"cont-{msg_id}",
                        disabled=not MNL_AVAILABLE,
                    ):
                        st.session_state._mnl_continue_loading_id = msg_id
                        st.rerun()

                    if (
                        MNL_AVAILABLE
                        and st.session_state._mnl_continue_loading_id == msg_id
                    ):
                        st.markdown("⏳ **Continuing...**")

                        try:
                            _continue_one_chunk(sess, msg_id)

                        except Exception as e:
                            sess["messages"].append(
                                {
                                    "id": new_msg_id("e"),
                                    "role": "assistant",
                                    "text": f"Error continuing: {e}",
                                    "ts": now_label(),
                                }
                            )

                        finally:
                            st.session_state._mnl_continue_loading_id = None

                        st.rerun()

                if ts:
                    st.markdown(
                        f'<div class="mnl-message-time">{ts}</div>',
                        unsafe_allow_html=True,
                    )

    generation_slot = st.empty()

    _learning_composer(bool(sess["messages"]) or PDF_TRIAL)
    if MNL_AVAILABLE and st.session_state._mnl_pending_request:
        _generate_pending_learning_response(sess, generation_slot)


def _learning_composer(active):
    spacer_class = "mnl-active-spacer" if active else "mnl-empty-spacer"
    st.markdown(f'<div class="{spacer_class}"></div>', unsafe_allow_html=True)

    current_mode = st.session_state.uib_mode
    composer_busy = bool(
        not MNL_AVAILABLE
        or st.session_state._mnl_pending_request
        or st.session_state._mnl_generating
    )
    composer_revision = st.session_state._mnl_composer_revision
    composer_text_key = f"mnl_prompt_{composer_revision}"
    with st.form(
        "mnl_composer",
        clear_on_submit=False,
        enter_to_submit=True,
        border=False,
    ):
        input_cols = st.columns([11, 0.75, 0.75, 0.75] + ([0.75] if PDF_TRIAL else []), gap="small")
        with input_cols[0]:
            st.text_input(
                "MNL_PROMPT",
                key=composer_text_key,
                label_visibility="collapsed",
                placeholder="Ask InI anything to learn...",
                disabled=composer_busy,
            )

        with input_cols[1]:
            with st.container(key="mnl_send"):
                send_submitted = st.form_submit_button(
                    "➤",
                    help="Send (Deep by default)",
                    type="primary" if current_mode == "deep" else "secondary",
                    disabled=composer_busy,
                    shortcut="Enter",
                )

        with input_cols[2]:
            with st.container(key="mnl_quiz"):
                quiz_selected = st.form_submit_button(
                    "Quiz",
                    help="Quiz",
                    type="primary" if current_mode == "quiz" else "secondary",
                    disabled=composer_busy,
                )

        with input_cols[3]:
            with st.container(key="mnl_overview"):
                overview_selected = st.form_submit_button(
                    "Overview",
                    help="Overview",
                    type="primary" if current_mode == "high" else "secondary",
                    disabled=composer_busy,
                )

        if PDF_TRIAL:
            with input_cols[4], st.container(key="mnl_attach"):
                attach = st.form_submit_button("+", help="Add a PDF")

    if PDF_TRIAL and attach:
        pdf_learning.upload_dialog(st.session_state.visitor_id)
    elif quiz_selected:
        _set_learning_mode("deep" if current_mode == "quiz" else "quiz")
    elif overview_selected:
        _set_learning_mode("deep" if current_mode == "high" else "high")
    elif send_submitted:
        st.session_state._mnl_send_payload = {
            "prompt": st.session_state.get(composer_text_key, ""),
            "mode": current_mode,
        }
        st.session_state._mnl_composer_revision += 1
        st.rerun()

def page_new_project() -> None:
    st.markdown(
        """
        <style>
        [data-testid="stMainBlockContainer"]:has(.project-page-marker) {
          width: min(100%, 980px);
          padding-top: clamp(2rem, 8vh, 5.5rem);
        }
        .project-page-marker { display: none; }
        .project-page-title {
          margin: 0 0 18px;
          color: #111827;
          font-size: clamp(34px, 5vw, 52px);
          font-weight: 720;
          letter-spacing: -0.035em;
          line-height: 1.08;
        }
        @media (max-width: 700px) {
          [data-testid="stMainBlockContainer"]:has(.project-page-marker) {
            padding-top: 2rem;
          }
          .project-page-title {
            max-width: 100%;
            margin-bottom: 14px;
            font-size: clamp(29px, 9vw, 38px);
            overflow-wrap: anywhere;
          }
        }
        </style>
        <div class="project-page-marker"></div>
        <h1 class="project-page-title">New Project · Coming soon</h1>
        """,
        unsafe_allow_html=True,
    )
    with st.container(key="project_unavailable_notice"):
        st.info(
            "Project creation is not available in this release. You can continue using New Chat.",
            icon=":material/construction:",
        )


# =========================
# Router
# =========================
if st.session_state.page == "Home":
    page_home()
elif st.session_state.page == "New Chat":
    page_new_chat()
elif st.session_state.page == "My New Learning":
    page_my_new_learning()
else:
    page_new_project()

# Keep InI's reading scale close to a comfortable conversational UI.  This
# final stylesheet is intentionally emitted after the page so it wins over
# component-local rules without changing card dimensions or responsive layout.
st.markdown(
    """
    <style>
    :root {
      --ini-reading-size: 16px;
      --ini-secondary-size: 15px;
      --ini-compact-size: 14px;
    }

    /* App navigation and persistent controls */
    [data-testid="stSidebar"] p,
    [data-testid="stSidebar"] a,
    [data-testid="stSidebar"] button,
    [data-testid="stSidebar"] label {
      font-size: var(--ini-compact-size) !important;
      line-height: 1.48 !important;
    }
    [data-testid="stMain"] input,
    [data-testid="stMain"] textarea,
    [data-testid="stMain"] input::placeholder,
    [data-testid="stMain"] textarea::placeholder {
      font-size: var(--ini-reading-size) !important;
    }
    [data-testid="stMain"] div.stButton > button,
    [data-testid="stMain"] div.stFormSubmitButton > button {
      font-size: var(--ini-secondary-size) !important;
    }

    /* Structured InI response cards */
    .ini-topic-profile__title,
    .ini-nc-section-title {
      font-size: 17px !important;
    }
    .ini-topic-profile__label,
    .ini-nc-your-question__label,
    .ini-nc-core-explanation__rule-label,
    .ini-nc-core-explanation__variables-label {
      font-size: 12px !important;
    }
    .ini-topic-profile__value,
    .ini-nc-prerequisites-panel__content,
    .ini-nc-intro-copy,
    .ini-nc-your-question__value,
    .ini-nc-core-explanation__overview,
    .ini-nc-core-explanation__step,
    .ini-nc-core-explanation__insight,
    .ini-nc-core-explanation__example,
    .ini-nc-learning-paths__list li,
    a.ini-nc-followup-panel__item {
      font-size: var(--ini-reading-size) !important;
    }
    .ini-nc-intro-copy__heading,
    .ini-nc-core-explanation__variable,
    .ini-nc-learning-loop__heading,
    .ini-nc-learning-loop__copy,
    .ini-nc-learning-loop__outcome,
    .ini-nc-continue-journey__copy,
    .ini-nc-continue-journey__destination,
    .ini-nc-learning-paths__heading {
      font-size: var(--ini-secondary-size) !important;
    }
    .ini-nc-continue-journey__heading {
      font-size: var(--ini-reading-size) !important;
    }
    .ini-nc-your-question__prompt {
      font-size: clamp(19px, 1.45vw, 23px) !important;
    }
    .ini-nc-core-explanation__rule {
      font-size: clamp(20px, 1.55vw, 24px) !important;
    }

    /* Knowledge Map and Question Map */
    .ini-nc-knowledge-map__node strong {
      font-size: var(--ini-secondary-size) !important;
    }
    .ini-nc-knowledge-map__node span,
    .ini-nc-knowledge-map__level-heading,
    .ini-nc-knowledge-map__question,
    .ini-nc-knowledge-map__branch-heading,
    .ini-nc-knowledge-map__leaf {
      font-size: var(--ini-secondary-size) !important;
    }
    .ini-nc-knowledge-map__node--question strong {
      font-size: 18px !important;
    }
    [data-testid="stRadio"] div[role="radiogroup"] label,
    [data-testid="stRadio"] div[role="radiogroup"] label p,
    [data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"])
      [data-testid="stToggle"] label,
    [data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stRadio"])
      [data-testid="stToggle"] p {
      font-size: var(--ini-compact-size) !important;
    }
    div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-marker)
      div.stButton > button {
      font-size: var(--ini-reading-size) !important;
      line-height: 1.52 !important;
    }
    div[class*="st-key-qmap_answer_card_"] [data-testid="stMarkdownContainer"],
    div[data-testid="stVerticalBlockBorderWrapper"]:has(.ini-nc-qmap-answer-marker)
      .ini_ai_inner {
      font-size: var(--ini-reading-size) !important;
    }

    @media (max-width: 700px) {
      :root {
        --ini-reading-size: 15.5px;
        --ini-secondary-size: 14.5px;
        --ini-compact-size: 13.5px;
      }
      [data-testid="stMain"],
      [data-testid="stMainBlockContainer"],
      [data-testid="stMainBlockContainer"] > div,
      [data-testid="stMainBlockContainer"] [data-testid="stVerticalBlock"],
      [data-testid="stMainBlockContainer"] [data-testid="stElementContainer"] {
        max-width: 100%;
        min-width: 0;
        box-sizing: border-box;
      }
      [data-testid="stMainBlockContainer"] p,
      [data-testid="stMainBlockContainer"] li,
      [data-testid="stMainBlockContainer"] h1,
      [data-testid="stMainBlockContainer"] h2,
      [data-testid="stMainBlockContainer"] h3,
      [data-testid="stMainBlockContainer"] h4 {
        overflow-wrap: anywhere;
      }
      [data-testid="stMainBlockContainer"] [data-testid="stAlert"] {
        width: 100%;
        max-width: 100%;
        min-width: 0;
        box-sizing: border-box;
      }
      [data-testid="stMainBlockContainer"] [data-testid="stAlert"] > div {
        min-width: 0;
      }
      .ini-nc-your-question__prompt {
        font-size: 18px !important;
      }
      .mnl-title { overflow-wrap: anywhere; }
      .mnl-header { max-width: 100%; }
      .st-key-project_unavailable_notice { max-width: 100%; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# =========================
# First Conversation Experience — static shell (Stage 2)
# =========================
fce_action = st.session_state.fce_pending_action
if fce_action:
    st.session_state.fce_pending_action = None
    st.session_state.fce_static_open = False
    st.session_state.fce_force_open = False
    if fce_action == "go-introduction":
        _reset_query_to_page("home")
    elif fce_action == "go-chat":
        _reset_query_to_page("chat")
    st.rerun()

# Keep the component mounted even after dismissal. Browser storage is the
# authority for first-visit visibility, so clearing site data can replay the
# welcome without requiring a brand-new Streamlit server session.
mount_fce_component = True
if mount_fce_component:
    fce_icon_path = Path(__file__).with_name("ini_buta_icon_cropped.png")
    fce_icon_data = "data:image/png;base64," + base64.b64encode(
        fce_icon_path.read_bytes()
    ).decode("ascii")
    render_fce(
        messages=FCE_MESSAGES,
        topics=FCE_TOPIC_EXAMPLES,
        quote=st.session_state.fce_quote,
        icon_data=fce_icon_data,
        visitor_id=st.session_state.visitor_id,
        force_open=st.session_state.fce_force_open,
        on_action_change=_capture_fce_action,
    )
