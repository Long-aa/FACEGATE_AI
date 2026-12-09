@echo off
chcp 65001 > nul
title FaceGate AI - Full Backend Unit & Security Test Suite
echo Running FRM01-FRM08 biometric unit tests...
python scripts\run_unit_tests.py
if errorlevel 1 exit /b 1
echo Running Phase 1-4, Reports & P0/P1 Security tests...
python -m unittest backend/tests/unit/test_phase1_alerts_and_realtime.py backend/tests/unit/test_phase2_alert_engine.py backend/tests/unit/test_phase3_hardware_rtsp_ai.py backend/tests/unit/test_phase4_enterprise_governance.py backend/tests/unit/test_reports_upgrade.py backend/tests/unit/test_security_auth_rbac_p0.py backend/tests/unit/test_biometric_accuracy_and_speed.py -v
exit /b %errorlevel%
