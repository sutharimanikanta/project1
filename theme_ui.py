from typing import TYPE_CHECKING, Literal

import streamlit as st

if TYPE_CHECKING:
    from application_tracker import ApplicationTracker


Theme = Literal["light", "dark"]


def apply_theme(
    tracker: "ApplicationTracker", *, dock_sidebar: bool = False
) -> Theme:
    saved_theme = tracker.theme_preference()
    control_key = "ui_theme_selection"
    if control_key not in st.session_state:
        st.session_state[control_key] = saved_theme.title()

    selection = st.radio(
        "Theme",
        ["Light", "Dark"],
        horizontal=True,
        key=control_key,
    )
    selected: Theme = "dark" if selection == "Dark" else "light"
    if selected != saved_theme:
        tracker.set_theme_preference(selected)

    colors = {
        "light": {
            "background": "#f7f9fc",
            "surface": "#ffffff",
            "surface_muted": "#eef3f8",
            "text": "#172033",
            "muted": "#526176",
            "border": "#d8e0eb",
            "primary": "#2563eb",
            "primary_hover": "#1d4ed8",
            "primary_text": "#ffffff",
            "success": "#e8f7ee",
            "warning": "#fff6df",
            "error": "#fdecec",
            "info": "#eaf3ff",
            "code": "#edf1f6",
        },
        "dark": {
            "background": "#0b1220",
            "surface": "#111a2b",
            "surface_muted": "#18243a",
            "text": "#e8edf5",
            "muted": "#aab6c8",
            "border": "#34425a",
            "primary": "#60a5fa",
            "primary_hover": "#3b82f6",
            "primary_text": "#07111f",
            "success": "#143528",
            "warning": "#3b3016",
            "error": "#421f25",
            "info": "#152f4b",
            "code": "#0f1929",
        },
    }[selected]

    sidebar_positioning = """
        section[data-testid="stSidebar"] [data-testid="stRadio"] {
            position: fixed !important;
            left: 1rem !important;
            bottom: 1rem !important;
            width: calc(18rem - 2rem) !important;
            z-index: 1000 !important;
            padding: 0.75rem;
            background: var(--app-surface) !important;
            border: 1px solid var(--app-border);
            border-radius: 0.6rem;
            box-shadow: 0 0.35rem 1.2rem rgba(0, 0, 0, 0.18);
        }
    """ if dock_sidebar else ""

    st.markdown(
        f"""
        <style>
        {sidebar_positioning}
        :root {{
            --app-bg: {colors["background"]};
            --app-surface: {colors["surface"]};
            --app-surface-muted: {colors["surface_muted"]};
            --app-text: {colors["text"]};
            --app-muted: {colors["muted"]};
            --app-border: {colors["border"]};
            --app-primary: {colors["primary"]};
            --app-primary-hover: {colors["primary_hover"]};
            --app-primary-text: {colors["primary_text"]};
            --app-code: {colors["code"]};
            color-scheme: {selected};
        }}

        html, body, .stApp, [data-testid="stAppViewContainer"] {{
            background: var(--app-bg) !important;
            color: var(--app-text) !important;
        }}
        [data-testid="stHeader"], [data-testid="stToolbar"],
        [data-testid="stSidebar"] {{
            background: var(--app-surface) !important;
            color: var(--app-text) !important;
        }}
        [data-testid="stMain"], [data-testid="stBottomBlockContainer"] {{
            color: var(--app-text) !important;
        }}
        h1, h2, h3, h4, h5, h6, p, label, summary,
        [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
        [data-testid="stMetricLabel"], [data-testid="stMetricValue"] {{
            color: var(--app-text) !important;
        }}
        .stCaption, [data-testid="stCaptionContainer"] {{
            color: var(--app-muted) !important;
        }}
        input, textarea, select,
        [data-baseweb="input"], [data-baseweb="textarea"],
        [data-baseweb="select"], [data-testid="stTextInput"] input,
        [data-testid="stTextArea"] textarea {{
            background-color: var(--app-surface) !important;
            color: var(--app-text) !important;
            border-color: var(--app-border) !important;
        }}
        div[data-testid="stMultiSelect"] [data-baseweb="select"] > div,
        div[data-testid="stSelectbox"] [data-baseweb="select"] > div {{
            background: var(--app-surface) !important;
            color: var(--app-text) !important;
        }}
        .stButton > button, .stDownloadButton > button {{
            background: var(--app-surface) !important;
            color: var(--app-text) !important;
            border: 1px solid var(--app-border) !important;
        }}
        .stButton > button[kind="primary"] {{
            background: var(--app-primary) !important;
            color: var(--app-primary-text) !important;
            border-color: var(--app-primary) !important;
        }}
        .stButton > button:hover, .stDownloadButton > button:hover {{
            border-color: var(--app-primary) !important;
        }}
        [data-testid="stExpander"], [data-testid="stChatMessage"],
        [data-testid="stMetric"], [data-testid="stForm"] {{
            background: var(--app-surface) !important;
            color: var(--app-text) !important;
            border-color: var(--app-border) !important;
        }}
        [data-testid="stAlert"][data-baseweb="notification"] {{
            border-color: var(--app-border) !important;
        }}
        [data-testid="stAlert"][kind="info"] {{
            background: {colors["info"]} !important;
        }}
        [data-testid="stAlert"][kind="success"] {{
            background: {colors["success"]} !important;
        }}
        [data-testid="stAlert"][kind="warning"] {{
            background: {colors["warning"]} !important;
        }}
        [data-testid="stAlert"][kind="error"] {{
            background: {colors["error"]} !important;
        }}
        [data-testid="stTabs"] button, [data-baseweb="tab-list"] {{
            color: var(--app-muted) !important;
            background: transparent !important;
        }}
        [data-testid="stTabs"] button[aria-selected="true"] {{
            color: var(--app-primary) !important;
        }}
        pre, code, [data-testid="stCode"] {{
            background: var(--app-code) !important;
            color: var(--app-text) !important;
        }}
        [data-testid="stDataFrame"], [data-testid="stDataEditor"],
        [data-testid="stTable"] {{
            background: var(--app-surface) !important;
            color: var(--app-text) !important;
            border-color: var(--app-border) !important;
        }}
        hr {{
            border-color: var(--app-border) !important;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )
    return selected
