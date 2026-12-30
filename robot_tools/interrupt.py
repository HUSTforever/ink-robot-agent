import re

# Check before skill / model routing. Avoid matching 不要停 and 画一个停车场.
def interrupt_action(text, *, visual=False):
    match = re.match(
        r'^(?:请|先|快|赶紧|小墨[，, ]*)*(停止绘画|停止|取消绘画|取消|停下来|暂停一下|别画了|不要画了|暂停|等一下|等等|停一下|停下|停)'
        r'(?=$|[，,。！!？? 啊呀吧啦了]|画错)', text.strip())
    if match:
        if match[1] in ('取消', '取消绘画') or (match[1] == '停止绘画' and not visual):
            return 'cancel'
        return 'pause'
