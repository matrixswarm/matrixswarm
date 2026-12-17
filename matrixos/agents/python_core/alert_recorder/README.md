# Alert Recorder 1.0.0

Add one `alert_recorder` to a Phoenix workspace under Monitoring. Include the
agent source in the deployment and keep signed packet delivery enabled. The
recorder needs no API key, external service, or access to other agents' logs.
For restart observations, deploy the matching Matrix and core health module too.

Open the recorder's **Agent Logs** in Phoenix and search for `[HIVE.ALERT]`.
With existing agent inventory and log read permissions, a local AI client can
also request the recorder's recent logs by its deployed agent ID. Live alert
reads have a separate session buffer.

## What gets recorded

- Every call received through `hive.alert@cmd_send_alert_msg` gets a timestamped
  entry in the normal rotating agent log. Repeats remain separate. The recorder
  does not forward messages, trigger remediation, or contact other agents.
- The sender comes from the verified packet Identity object. In a Forensic
  Detective report, the sender is the detective. The trigger and incident ID
  are report details. Missing or invalid identity yields an anonymous receipt
  with the message omitted.
- Text is flattened to one line. The displayed message is limited to 2,048
  characters and longer text ends in an ellipsis. Normal logger redaction and
  the deployment's log encryption settings apply. Treat alert text as
  untrusted, potentially sensitive data.
- Matrix sends restart observations separately on `hive.recorder.spawn`.
  The default check counts three or more recorded process starts in the
  preceding 60 seconds, including the initial start. It records entry into
  the condition and when the count drops below the threshold. A cleared
  window alone says nothing about service health.

The recorder works with Phoenix closed. It sees only calls delivered to it.
It cannot reconstruct earlier events, alerts suppressed at the source, or
messages addressed only to other recipients. A receipt does not prove delivery
to a phone or mailbox. History is limited by normal log rotation.
