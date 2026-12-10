python3 -c "import json,os; expected=json.load(open(\"pb-stage-opt-env\")); assert all(os.environ.get(k)==v for k,v in expected.items())"
