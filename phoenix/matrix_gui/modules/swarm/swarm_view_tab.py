# modules/swarm/swarm_view_tab.py
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QTextEdit
from matrix_gui.core.event_bus import EventBus


class SwarmViewTab(QWidget):
    def __init__(self, agent_id=None):
        super().__init__()
        self.agent_id = agent_id

        self.layout = QVBoxLayout(self)

        # Agent target
        self.agent_label = QLabel(f"Agent Target: {self.agent_id if self.agent_id else 'unknown'}")
        # Log Panel (Tab Local)
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)

        #self.layout.addWidget(self.agent_label)
        #self.layout.addWidget(QLabel("Logs:"))
        #self.layout.addWidget(self.log_output)



        # Optional: Subscribe to local log stream for this agent
        EventBus.on("log.append", self.append_log)

    def append_log(self, message, agent=None):
        if agent and self.agent_id and agent != self.agent_id:
            return  # ignore messages for other agents
        self.log_output.append(message)

    def set_agent(self, agent_id):
        self.agent_id = agent_id
        self.agent_label.setText(f"Agent Target: {agent_id}")
