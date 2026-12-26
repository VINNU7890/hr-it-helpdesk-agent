-- HR/IT Helpdesk Agent — PostgreSQL Schema & Seed Data
-- Used by Docker Compose (postgres:16-alpine) and mirrored automatically by local SQLite fallback.

CREATE TABLE IF NOT EXISTS employees (
    employee_id     VARCHAR(16) PRIMARY KEY,
    full_name       VARCHAR(120) NOT NULL,
    email           VARCHAR(160) UNIQUE NOT NULL,
    phone           VARCHAR(40),
    ssn_last4       CHAR(4),
    department      VARCHAR(80) NOT NULL,
    role_title      VARCHAR(100) NOT NULL,
    manager_id      VARCHAR(16),
    office_location VARCHAR(80) NOT NULL,
    work_mode       VARCHAR(24) NOT NULL CHECK (work_mode IN ('remote', 'hybrid', 'onsite')),
    hire_date       DATE NOT NULL,
    annual_salary   INTEGER NOT NULL, -- Sensitive PII: never exposed directly by MCP tools
    status          VARCHAR(24) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'on_leave', 'terminated'))
);

CREATE TABLE IF NOT EXISTS leave_balances (
    id              SERIAL PRIMARY KEY,
    employee_id     VARCHAR(16) NOT NULL REFERENCES employees(employee_id) ON DELETE CASCADE,
    leave_year      INTEGER NOT NULL,
    annual_total    INTEGER NOT NULL,
    annual_used     INTEGER NOT NULL,
    sick_total      INTEGER NOT NULL,
    sick_used       INTEGER NOT NULL,
    personal_total  INTEGER NOT NULL,
    personal_used   INTEGER NOT NULL,
    carry_over      INTEGER NOT NULL DEFAULT 0,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (employee_id, leave_year)
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id        VARCHAR(24) PRIMARY KEY,
    employee_id     VARCHAR(16) REFERENCES employees(employee_id) ON DELETE SET NULL,
    asset_type      VARCHAR(40) NOT NULL,
    model           VARCHAR(120) NOT NULL,
    serial_number   VARCHAR(64) UNIQUE NOT NULL,
    assigned_date   DATE NOT NULL,
    warranty_expiry DATE NOT NULL,
    status          VARCHAR(24) NOT NULL DEFAULT 'assigned' CHECK (status IN ('assigned', 'in_repair', 'returned', 'available'))
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id       VARCHAR(24) PRIMARY KEY,
    employee_id     VARCHAR(16) NOT NULL REFERENCES employees(employee_id) ON DELETE CASCADE,
    category        VARCHAR(16) NOT NULL CHECK (category IN ('HR', 'IT')),
    priority        VARCHAR(16) NOT NULL DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high', 'critical')),
    subject         VARCHAR(180) NOT NULL,
    description     TEXT NOT NULL,
    status          VARCHAR(24) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'resolved', 'closed')),
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Seed Employees (includes E102 explicitly mentioned in assignment prompt)
INSERT INTO employees (employee_id, full_name, email, phone, ssn_last4, department, role_title, manager_id, office_location, work_mode, hire_date, annual_salary, status) VALUES
('E101', 'Aarav Mehta',    'aarav.mehta@acmecorp.example',    '+1-415-555-0101', '4821', 'Engineering',   'Engineering Manager',    NULL,   'San Francisco', 'hybrid', '2021-03-15', 165000, 'active'),
('E102', 'Priya Sharma',   'priya.sharma@acmecorp.example',   '+1-415-555-0102', '7394', 'Engineering',   'Senior Software Engineer','E101','Bengaluru',     'hybrid', '2022-07-01', 142000, 'active'),
('E103', 'Daniel Brooks',  'daniel.brooks@acmecorp.example',  '+1-212-555-0103', '1956', 'Product',       'Product Manager',        'E106', 'New York',      'remote', '2023-01-10', 135000, 'active'),
('E104', 'Sofia Martinez', 'sofia.martinez@acmecorp.example', '+1-512-555-0104', '6042', 'People Ops',    'HR Business Partner',    'E106', 'Austin',        'hybrid', '2020-11-02', 112000, 'active'),
('E105', 'Liam O''Connor', 'liam.oconnor@acmecorp.example',   '+1-206-555-0105', '8813', 'IT Security',   'Senior IT Specialist',   'E101', 'Seattle',       'onsite', '2022-02-20', 124000, 'active'),
('E106', 'Maya Lin',       'maya.lin@acmecorp.example',       '+1-415-555-0106', '3370', 'Operations',    'VP of Operations',       NULL,   'San Francisco', 'hybrid', '2019-06-12', 210000, 'active'),
('E107', 'Noah Patel',     'noah.patel@acmecorp.example',     '+1-312-555-0107', '5529', 'Finance',       'Financial Analyst',      'E106', 'Chicago',       'remote', '2024-04-08',  96000, 'active'),
('E108', 'Elena Rossi',    'elena.rossi@acmecorp.example',    '+1-617-555-0108', '2147', 'Design',        'Lead Product Designer',  'E103', 'Boston',        'hybrid', '2021-09-27', 130000, 'on_leave')
ON CONFLICT (employee_id) DO NOTHING;

-- Seed Leave Balances (2026)
INSERT INTO leave_balances (employee_id, leave_year, annual_total, annual_used, sick_total, sick_used, personal_total, personal_used, carry_over) VALUES
('E101', 2026, 22, 10, 12, 2, 4, 1, 3),
('E102', 2026, 20,  6, 12, 3, 4, 1, 2),
('E103', 2026, 20,  9, 12, 1, 4, 2, 0),
('E104', 2026, 22,  5, 12, 4, 4, 0, 4),
('E105', 2026, 20, 14, 12, 0, 4, 1, 1),
('E106', 2026, 25,  8, 12, 1, 5, 2, 5),
('E107', 2026, 18,  4, 12, 2, 4, 1, 0),
('E108', 2026, 20, 15, 12, 6, 4, 3, 2)
ON CONFLICT (employee_id, leave_year) DO NOTHING;

-- Seed Assigned Hardware Assets
INSERT INTO assets (asset_id, employee_id, asset_type, model, serial_number, assigned_date, warranty_expiry, status) VALUES
('AST-2001', 'E101', 'Laptop',  'MacBook Pro 16" M3 Pro', 'C02X9101MP16', '2024-01-15', '2027-01-15', 'assigned'),
('AST-2002', 'E102', 'Laptop',  'MacBook Pro 14" M3 Pro', 'C02X9102MP14', '2024-06-10', '2027-06-10', 'assigned'),
('AST-2003', 'E102', 'Monitor', 'Dell UltraSharp U2723QE 27"', 'DLU27-88210', '2024-06-12', '2027-06-12', 'assigned'),
('AST-2004', 'E103', 'Laptop',  'ThinkPad X1 Carbon Gen 12', 'PF4X9103TP12', '2024-02-20', '2027-02-20', 'assigned'),
('AST-2005', 'E104', 'Laptop',  'MacBook Air 15" M3',     'C02X9104MA15', '2024-03-05', '2027-03-05', 'assigned'),
('AST-2006', 'E105', 'Laptop',  'ThinkPad P16s Gen 3',    'PF4X9105TP16', '2024-05-01', '2027-05-01', 'assigned'),
('AST-2007', 'E105', 'YubiKey', 'YubiKey 5C NFC',         'YK5C-774102',  '2024-05-01', '2029-05-01', 'assigned'),
('AST-2008', 'E107', 'Laptop',  'Dell Latitude 7450',     'DLL74-90432',  '2024-04-08', '2027-04-08', 'assigned'),
('AST-2009', 'E108', 'Laptop',  'MacBook Pro 14" M3 Max', 'C02X9108MP14', '2024-08-19', '2027-08-19', 'in_repair')
ON CONFLICT (asset_id) DO NOTHING;

-- Seed Existing Helpdesk Tickets
INSERT INTO tickets (ticket_id, employee_id, category, priority, subject, description, status) VALUES
('TKT-1001', 'E102', 'IT', 'medium', 'VPN disconnects every 30 minutes on macOS', 'GlobalProtect drops connection after sleep mode on MacBook Pro 14.', 'in_progress'),
('TKT-1002', 'E103', 'HR', 'low',    'Parental leave policy clarification', 'Requesting confirmation of paid weeks for non-birthing parents.', 'resolved'),
('TKT-1003', 'E108', 'IT', 'high',   'Trackpad unresponsive on AST-2009', 'Device sent to depot repair; loaner laptop requested.', 'open'),
('TKT-1004', 'E107', 'IT', 'medium', 'Request Excel Power Query license', 'Need add-in enabled for Q4 variance forecasting.', 'open')
ON CONFLICT (ticket_id) DO NOTHING;
