python3 -c "import json,os; json.dump({k:os.environ.get(k) for k in (\"JAVA_HOME\",\"PATH\",\"JAVA_HOME_17_X64\",\"JAVA_HOME_21_X64\")},open(\"pb-stage-opt-env\",\"w\"))"
