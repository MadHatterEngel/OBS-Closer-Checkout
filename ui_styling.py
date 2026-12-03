import streamlit as st
import base64

def get_base64_of_bin_file(bin_file):
    with open(bin_file, 'rb') as f:
        data = f.read()
    return base64.b64encode(data).decode()

def apply_custom_css():
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&display=swap');

        /* Global App Styling - Clean, flat modern off-white */
        .stApp {
            background-color: #FAFAF8;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
            color: #1E1E1E;
        }

        /* Ensure bottom actions clear Streamlit Cloud's floating "Manage app" badge */
        .block-container {
            padding-bottom: 5rem !important;
        }

        /* Typography - Sleek Headers */
        h1, h2, h3, h4, h5, h6 {
            color: #1E1E1E !important;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
            font-weight: 800 !important;
            letter-spacing: -0.5px;
            text-shadow: none !important;
        }

        /* Input Fields & Text Areas - Flat and minimalistic */
        .stTextInput>div>div>input,
        .stSelectbox>div>div>select,
        .stNumberInput>div>div>input {
            background-color: #FFFFFF !important;
            color: #1E1E1E !important;
            border: 1px solid #D1D1D1 !important;
            border-radius: 8px;
            font-weight: 400;
            font-size: 16px;
            padding: 10px 12px;
            box-shadow: none !important;
        }

        /* Focus state for inputs */
        .stTextInput>div>div>input:focus,
        .stSelectbox>div>div>select:focus {
            border-color: #E41B23 !important;
            box-shadow: 0 0 0 2px rgba(228, 27, 35, 0.2) !important;
        }

        /* Unified Button Base (scoped to app buttons so Streamlit header/dialog chrome is untouched) */
        .stButton button[data-testid^="stBaseButton-"],
        .stDownloadButton button[data-testid^="stBaseButton-"],
        .stFormSubmitButton button[data-testid^="stBaseButton-"] {
            border-radius: 8px !important;
            min-height: 44px !important;
            padding: 10px 18px !important;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
            font-weight: 700 !important;
            font-size: 15px !important;
            letter-spacing: 0.01em;
            transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
        }

        /* Keep button labels vertically centered and unaffected by global paragraph sizing */
        .stButton button[data-testid^="stBaseButton-"] p,
        .stDownloadButton button[data-testid^="stBaseButton-"] p,
        .stFormSubmitButton button[data-testid^="stBaseButton-"] p {
            margin: 0 !important;
            font-size: inherit !important;
            font-weight: inherit !important;
            line-height: 1.25 !important;
            color: inherit !important;
        }

        /* Primary CTA: Solid Outback Red (unified with bulk uploader primary button) */
        .stButton button[data-testid="stBaseButton-primary"],
        .stDownloadButton button[data-testid="stBaseButton-primary"],
        .stFormSubmitButton button[data-testid="stBaseButton-primaryFormSubmit"] {
            background-color: #E41B23 !important;
            color: #FFFFFF !important;
            border: 1px solid #E41B23 !important;
            box-shadow: 0 2px 4px rgba(0, 0, 0, 0.12) !important;
        }
        .stButton button[data-testid="stBaseButton-primary"]:hover:not(:disabled),
        .stButton button[data-testid="stBaseButton-primary"]:active:not(:disabled),
        .stDownloadButton button[data-testid="stBaseButton-primary"]:hover:not(:disabled),
        .stFormSubmitButton button[data-testid="stBaseButton-primaryFormSubmit"]:hover:not(:disabled) {
            background-color: #C0141D !important;
            border-color: #C0141D !important;
            color: #FFFFFF !important;
        }

        /* Secondary Action: Clean Neutral Outlined */
        .stButton button[data-testid="stBaseButton-secondary"],
        .stDownloadButton button[data-testid="stBaseButton-secondary"],
        .stFormSubmitButton button[data-testid="stBaseButton-secondaryFormSubmit"] {
            background-color: #FFFFFF !important;
            color: #1E1E1E !important;
            border: 1.5px solid #CFCBC4 !important;
            box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04) !important;
        }
        .stButton button[data-testid="stBaseButton-secondary"]:hover:not(:disabled),
        .stButton button[data-testid="stBaseButton-secondary"]:active:not(:disabled),
        .stDownloadButton button[data-testid="stBaseButton-secondary"]:hover:not(:disabled),
        .stFormSubmitButton button[data-testid="stBaseButton-secondaryFormSubmit"]:hover:not(:disabled) {
            background-color: #F2EFEA !important;
            border-color: #9E988F !important;
            color: #1E1E1E !important;
        }

        /* Tertiary / Destructive Action: Muted Ghost Red (tappable, clearly distinct from primary CTA) */
        .stButton button[data-testid="stBaseButton-tertiary"],
        .stDownloadButton button[data-testid="stBaseButton-tertiary"],
        .stFormSubmitButton button[data-testid="stBaseButton-tertiaryFormSubmit"] {
            background-color: #FFF5F5 !important;
            color: #B42318 !important;
            border: 1px solid #F1C4C0 !important;
            box-shadow: none !important;
        }
        .stButton button[data-testid="stBaseButton-tertiary"]:hover:not(:disabled),
        .stButton button[data-testid="stBaseButton-tertiary"]:active:not(:disabled),
        .stDownloadButton button[data-testid="stBaseButton-tertiary"]:hover:not(:disabled),
        .stFormSubmitButton button[data-testid="stBaseButton-tertiaryFormSubmit"]:hover:not(:disabled) {
            background-color: #FDE8E8 !important;
            border-color: #E41B23 !important;
            color: #911810 !important;
        }

        /* Disabled Button Styling (Flat Grey across all variants) */
        .stButton button[data-testid^="stBaseButton-"]:disabled,
        .stDownloadButton button[data-testid^="stBaseButton-"]:disabled,
        .stFormSubmitButton button[data-testid^="stBaseButton-"]:disabled,
        .stButton button[data-testid^="stBaseButton-"][disabled],
        .stDownloadButton button[data-testid^="stBaseButton-"][disabled],
        .stFormSubmitButton button[data-testid^="stBaseButton-"][disabled] {
            background-color: #E6E4E0 !important;
            color: #8C8882 !important;
            border: 1px solid #D8D5D0 !important;
            box-shadow: none !important;
            cursor: not-allowed !important;
            opacity: 1 !important;
        }

        /* Mobile-sized touch targets on narrow viewports even without apply_mobile_tweaks() */
        @media (max-width: 768px) {
            .stButton button[data-testid^="stBaseButton-"],
            .stDownloadButton button[data-testid^="stBaseButton-"],
            .stFormSubmitButton button[data-testid^="stBaseButton-"] {
                min-height: 48px !important;
                font-size: 16px !important;
            }
        }

        /* DataFrame / Tables (Clean borders) */
        [data-testid="stTable"], [data-testid="stDataFrame"] {
            background-color: #FFFFFF !important;
            border: 1px solid #EAEAEA !important;
            border-radius: 8px;
            color: #1E1E1E !important;
        }

        /* Keyed Card Containers (stable st-key classes replacing brittle nested DOM selectors) */
        [data-testid="stVerticalBlock"].st-key-session_bar {
            background-color: #FFFFFF;
            border: 1px solid #E6E2DC;
            border-radius: 8px;
            padding: 10px 12px;
            margin-bottom: 8px;
            box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
        }

        [data-testid="stVerticalBlock"][class*="st-key-task_card_"] {
            background-color: #FFFFFF;
            border: 1px solid #E6E2DC;
            border-left: 4px solid #E41B23;
            border-radius: 8px;
            padding: 14px 14px 12px 14px;
            margin-bottom: 12px;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
        }

        [data-testid="stVerticalBlock"][class*="st-key-task_card_warn_"] {
            border-left-color: #D97706;
        }

        [data-testid="stVerticalBlock"][class*="st-key-edit_card_"] {
            background-color: #FFFFFF;
            border: 1px solid #DCD7D0;
            border-radius: 8px;
            padding: 14px;
            margin-bottom: 8px;
            box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
        }

        /* Top Navigation/Header Bar Fixes */
        header[data-testid="stHeader"] {
            background-color: #FAFAF8 !important;
        }

        /* Preserve Streamlit's native semantic alert colors (success/warning/error/info) */
        [data-testid="stAlertContainer"] {
            border-radius: 8px !important;
        }

        /* Failure diagnosis pill: distinguishes "AI saw Photo #X" vs "No photo matched" */
        .photo-match-badge {
            display: inline-block;
            font-size: 0.84rem;
            font-weight: 600;
            line-height: 1.35;
            padding: 5px 10px;
            border-radius: 6px;
            margin: 2px 0 6px 0;
            background-color: #F3F2EE;
            color: #2D2A28;
            border: 1px solid #D8D4CC;
        }
        .photo-match-badge.missing {
            background-color: #FEF3C7;
            color: #92400E;
            border-color: #F59E0B;
        }

        /* Logo Styling */
        .mh-logo {
            max-width: 150px;
            display: block;
            margin-left: auto;
            margin-right: auto;
            margin-bottom: 10px;
            margin-top: 0px;
        }

        /* Tabs styling */
        button[data-baseweb="tab"] {
            background-color: transparent !important;
            color: #6C6C6C !important;
            border: none !important;
            border-bottom: 2px solid transparent !important;
            font-weight: 600;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
            padding-bottom: 10px;
        }
        button[data-baseweb="tab"][aria-selected="true"] {
            color: #E41B23 !important;
            border-bottom: 2px solid #E41B23 !important;
            background-color: transparent !important;
        }

        </style>
        """,
        unsafe_allow_html=True
    )

def apply_mobile_tweaks():
    st.markdown("""
    <style>
    /* Force Streamlit main container to be wider on mobile and leave clearance for "Manage app" */
    .block-container {
        padding-top: 3rem !important;
        padding-bottom: 5.5rem !important;
        padding-left: 1rem !important;
        padding-right: 1rem !important;
        max-width: 100% !important;
    }

    /* Generous >= 48px touch targets on the closer app (gloved/wet hands in kitchen) */
    .stButton button[data-testid^="stBaseButton-"],
    .stDownloadButton button[data-testid^="stBaseButton-"],
    .stFormSubmitButton button[data-testid^="stBaseButton-"] {
        min-height: 48px !important;
        font-size: 16px !important;
        padding: 12px 18px !important;
    }

    /* Make typography tighter */
    h1 { font-size: 1.5rem !important; margin-bottom: 0px !important; padding-bottom: 0px !important; }
    h2 { font-size: 1.2rem !important; margin-bottom: 0px !important; padding-bottom: 0px !important; }
    h3 { font-size: 1.0rem !important; }
    p { margin-bottom: 0.2rem !important; font-size: 0.9rem !important; }
    hr { margin: 0.5em 0 !important; }
    </style>
    """, unsafe_allow_html=True)
