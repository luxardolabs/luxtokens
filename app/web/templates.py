"""The one shared Jinja templates instance for web pages."""

from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import StrictUndefined

from app.core.config import settings
from app.services.views.layout_view_service import LayoutViewService, layout_context
from app.services.views.navigation_view_service import navigation_context
from app.web.template_filters import register_filters

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "web"

# navigation_context: the one registry's links (the pages, the admin's tabs, the gear menu's foot,
# sign-out), resolved by route name per request; layout_context: the signed-in admin's name and the admin's tabs.
templates = Jinja2Templates(
    directory=TEMPLATE_DIR, context_processors=[navigation_context, layout_context]
)
templates.env.undefined = StrictUndefined
templates.env.globals["static_version"] = settings.build_commit
# The running build, named at the foot of the gear menu (partials/settings.html).
templates.env.globals["build"] = LayoutViewService.build_stamp(
    settings.build_version, settings.build_commit, settings.build_timestamp
)
templates.env.globals["display_tz"] = settings.default_timezone
register_filters(templates)
