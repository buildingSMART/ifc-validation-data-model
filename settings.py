import os
from dotenv import load_dotenv

from django.core.exceptions import ImproperlyConfigured

from .outcome_limits import DEFAULT_MAX_CHARS, DEFAULT_MAX_ITEMS

load_dotenv()

# to update records in Django DB, we need a Django user context
DJANGO_DB_USER_CONTEXT = os.environ.get("DJANGO_DB_USER_CONTEXT", "SYSTEM")

# timeout for each subprocess
TASK_TIMEOUT_LIMIT = float(os.environ.get("TASK_TIMEOUT_LIMIT", 90 * 60))  # 90 min

# size limits for a stored outcome value (ValidationOutcome.expected / .observed),
# see outcome_limits.py
OUTCOME_MAX_LIST_ITEMS = int(os.environ.get("OUTCOME_MAX_LIST_ITEMS", DEFAULT_MAX_ITEMS))
OUTCOME_MAX_FIELD_CHARS = int(os.environ.get("OUTCOME_MAX_FIELD_CHARS", DEFAULT_MAX_CHARS))

# location where files are physically stored
MEDIA_ROOT = os.environ.get('MEDIA_ROOT', '/files_storage')
try:
    os.makedirs(MEDIA_ROOT, exist_ok=True)
except Exception as err:
    msg = "Configuration for MEDIA_ROOT is invalid: '{}' does not exist and could not be created ({})."
    raise ImproperlyConfigured(msg.format(MEDIA_ROOT, err))
