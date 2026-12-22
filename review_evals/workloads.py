"""Select the workload operations used by the experiment lifecycle."""
def workload_for(config):
    name = config.get('workload', 'review')
    if name == 'review':
        from . import review
        return review
    if name == 'bot':
        from . import bot
        return bot
    raise ValueError(f"Unknown workload: {name}")
