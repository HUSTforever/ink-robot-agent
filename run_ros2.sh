#!/usr/bin/env bash
# Start the robot-agent web service using the ROS 2 MuJoCo PiPER backend.
# Start the simulator node in another terminal first:
#   source /home/zdl/cx/ros2/env.sh && ros2 run inksteps_piper_sim piper_sim_node
set -eu
cd "$(dirname "$0")"
source /home/zdl/cx/ros2/env.sh
unset PYTHONHOME
export ROBOT_BACKEND="${ROBOT_BACKEND:-ros2}"
if ! ros2 service list 2>/dev/null | grep -qx '/sim/load'; then
  echo '未发现 /sim/load：请先在另一个终端执行 source /home/zdl/cx/ros2/env.sh && ros2 run inksteps_piper_sim piper_sim_node' >&2
  exit 1
fi
exec python3 -m uvicorn main:app --host 127.0.0.1 --port "${PORT:-8766}"
