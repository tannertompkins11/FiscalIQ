import atexit

from .support import tearDownTemplates

atexit.register(tearDownTemplates)
