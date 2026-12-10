test "$(java -version 2>&1 | head -1 | cut -d\" -f2)" = "21.0.5" && test "$(cat pb-stage-opt-marker)" = before && printf "after" >> pb-stage-opt-marker
