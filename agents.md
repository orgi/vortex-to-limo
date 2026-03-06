# General Agent Instructions

* For any change to any python script, make sure to ALWAYS modify an existing test OR add a new one, depending on whether you changed a feature, fixed a but or added a new feature
* Make sure to always check the python code using the usual tools like ruff
* ALWAYS do a dry run after a change sessions is complete. Assume to find Vortex here: ~/.config/steamtinkerlaunch/vortex
* For installing python packages ALWAYS use uv / pyproject.toml
* NEVER implement fallback solutions if not explicitly requested to do so. Keep it simple stupid.
* NEVER gracefully fail or ignore errors. ALWAYS immediately break on errors & fix the script if it contains a bug
* ALWAYS make sure to keep the README.md up-to-date. It shall not only describe how to use the tool, but also how to add new features or bug fixes and which external dependencies will be required
