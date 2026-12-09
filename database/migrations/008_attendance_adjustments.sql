-- Migration 008: HR Attendance Adjustments & Leave Exceptions
CREATE TABLE IF NOT EXISTS attendance_adjustments (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    employee_id VARCHAR(50) NOT NULL,
    work_date VARCHAR(10) NOT NULL,
    adjustment_type VARCHAR(50) NOT NULL,
    work_credit_override DOUBLE PRECISION,
    custom_check_in VARCHAR(10),
    custom_check_out VARCHAR(10),
    reason TEXT,
    approved_by VARCHAR(120),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_att_adj_emp_date UNIQUE (employee_id, work_date)
);

CREATE INDEX IF NOT EXISTS idx_att_adj_emp ON attendance_adjustments(employee_id);
CREATE INDEX IF NOT EXISTS idx_att_adj_date ON attendance_adjustments(work_date);
