class Simulator:
    def __init__(self, strokes):
        self.strokes = strokes
        self.index = self.elapsed = 0
        self.state = 'ready'
        self.speed = 1
        self.teaching = False

    def control(self, action):
        if action == 'start' and self.state in ('ready','completed','cancelled'):
            self.index = self.elapsed = 0
            self.state = 'drawing'
        elif action == 'pause' and self.state == 'drawing':
            self.state = 'paused'
        elif action == 'resume' and self.state == 'paused':
            self.state = 'drawing'
        elif action == 'cancel' and self.state in ('paused','drawing'):
            self.state = 'cancelled'
        elif action in ('faster','slower'):
            self.speed = max(.25,min(4,self.speed * (2 if action == 'faster' else .5)))
        elif action in ('teach','auto'):
            self.teaching = action == 'teach'

    def advance(self, ms):
        events = []
        if self.state != 'drawing':
            return events
        self.elapsed += ms * self.speed
        while self.index < len(self.strokes):
            stroke = self.strokes[self.index]
            if self.elapsed < stroke['ms'][-1]:
                break
            self.elapsed -= stroke['ms'][-1]
            self.index += 1
            events.append('stroke_completed')
            done = self.index == len(self.strokes)
            if done or self.strokes[self.index]['group'] != stroke['group']:
                events.append('group_completed')
                if done or self.teaching:
                    self.elapsed = 0
                    self.state = 'completed' if done else 'paused'
                    if done:
                        events.append('drawing_completed')
                    break
        return events
