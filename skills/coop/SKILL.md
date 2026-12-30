---
name: coop
description: 两个人轮流接手，每画完一组就停下换人。用户说“合作画”“轮流画”“接力画”或想轮流完成当前画稿时使用。
metadata:
  title: 合作画
  triggers: 合作画, 合作模式, 轮流画, 接力画, 一起轮流画
  exits: 退出合作, 结束合作, 取消合作, 退出合作画, 结束合作画
---

# 合作画

两人轮流接力，每组画完就停下换人。

## 步骤

1. 确认当前画稿和分组，从“你”开始。
2. 轮到谁，谁说“下一步”或调用 `coop_next`，画出下一组。
3. 每画完一组自动停下换人；说“换人”或调用 `coop_swap` 可不落笔直接换人。
4. 最后一组画完后按合作画完成回执收尾。

## 边界

- 基础控制使用 `draw_control(action=start/pause/resume/cancel/draw_all)` 与 `state`。
- 退出时说“退出合作”或让 `use_skill` 传入 `off`。
- 只使用回执中的 `next_turn` / `next_part` 与用户交流，不预测进度。
