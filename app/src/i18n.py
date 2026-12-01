import gettext
import os

_localedir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
_translation = gettext.translation("howdy", localedir=_localedir, fallback=True)

_ = _translation.gettext
