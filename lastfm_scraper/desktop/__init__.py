"""Desktop app. ``model`` is Qt-free: the app's backend thread polls it and forwards the results.
``app``, ``worker`` and ``bridge`` need PySide6 (the ``desktop`` extra) and are imported lazily."""
