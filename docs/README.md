# Documentation index

**Status of the platform: built and tested locally; NOT DEPLOYED.** Start with
[Production_Readiness_Checklist.md](Production_Readiness_Checklist.md).

## Required document set

| # | Document | What it answers |
|---|---|---|
| 1 | [../README.md](../README.md) | What the project is, milestone status, how to run the tests |
| 2 | [Architecture.md](Architecture.md) | Components, where they run, design decisions, differences from the original design |
| 3 | [Deployment_Guide.md](Deployment_Guide.md) | Step-by-step first deployment, with approval gates |
| 4 | [AWS_Infrastructure.md](AWS_Infrastructure.md) | Every AWS resource the Terraform would create |
| 5 | [Collector_Configuration.md](Collector_Configuration.md) | Collector and publisher settings, spool sizing |
| 6 | [FortiAnalyzer_Forwarding.md](FortiAnalyzer_Forwarding.md) | What the FortiAnalyzer administrator must configure; open questions |
| 7 | [Data_Flow.md](Data_Flow.md) | The life of one log event, guarantees at each hop |
| 8 | [Database_Design.md](Database_Design.md) | Tables, migrations, database roles |
| 9 | [API_Documentation.md](API_Documentation.md) | Every API endpoint, permissions, errors |
| 10 | [AI_Agent_Design.md](AI_Agent_Design.md) | How the investigation agent works and what it may not do |
| 11 | [Security_Architecture.md](Security_Architecture.md) | Trust boundaries, identity, encryption, residual risks |
| 12 | [IAM_Permissions.md](IAM_Permissions.md) | Every IAM role and policy; database login model |
| 13 | [Network_Firewall_Matrix.md](Network_Firewall_Matrix.md) | Every network flow and where it is enforced |
| 14 | [Cost_Estimation.md](Cost_Estimation.md) | Monthly cost estimate and its assumptions |
| 15 | [Backup_Recovery.md](Backup_Recovery.md) | What is backed up and how to restore it |
| 16 | [Disaster_Recovery.md](Disaster_Recovery.md) | Loss scenarios and recovery procedures |
| 17 | [Monitoring_Runbook.md](Monitoring_Runbook.md) | Alarms, metrics, what to do when one fires |
| 18 | [Troubleshooting.md](Troubleshooting.md) | Symptom-first guide |
| 19 | [Testing_Report.md](Testing_Report.md) | Every test performed, results, what was not tested |
| 20 | [Rollback_Plan.md](Rollback_Plan.md) | Rollback per layer; what cannot be rolled back |
| 21 | [Production_Readiness_Checklist.md](Production_Readiness_Checklist.md) | Go-live blockers and requirement status |

## Other material

| Folder | Content |
|---|---|
| [runbooks/](runbooks/README.md) | 13 operational runbooks |
| [milestone-0/](milestone-0/) … [milestone-10/](milestone-10/) | Milestone reports and the detailed documents written at each stage. Where a milestone document and a document above disagree, the document above is current |
