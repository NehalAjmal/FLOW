# sitecustomize.py, copied into the beta package's portable Python (runtime\python).
# The backend ships as .pyc only. python-dotenv's find_dotenv() normally looks for
# .env next to the calling .py file, which no longer exists, so it fails. In the
# package the launcher always starts Python inside runtime\backend, where the .env
# is, so search from the current folder instead. Developer installs never load this.
try:
    import dotenv
    import dotenv.main

    _find = dotenv.main.find_dotenv

    def find_dotenv(filename=".env", raise_error_if_not_found=False, usecwd=True):
        return _find(filename, raise_error_if_not_found, True)

    dotenv.find_dotenv = dotenv.main.find_dotenv = find_dotenv
except Exception:      # e.g. while pip is still installing packages
    pass
