"""The one shared Jinja templates instance for web pages."""

from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import StrictUndefined

from app.core.config import settings
from app.services.views.layout_view_service import build_stamp, layout_context
from app.web.template_filters import register_filters

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "web"

# layout_context: the shell's links (pages, the admin tabs, sign-out), resolved by route name
# per request (luxcapital's app/web/templates.py).
templates = Jinja2Templates(directory=TEMPLATE_DIR, context_processors=[layout_context])
templates.env.undefined = StrictUndefined
templates.env.globals["static_version"] = settings.build_commit
# The running build, named at the foot of the gear menu (partials/settings.html).
templates.env.globals["build"] = build_stamp(
    settings.build_version, settings.build_commit, settings.build_timestamp
)
templates.env.globals["display_tz"] = settings.default_timezone
register_filters(templates)
