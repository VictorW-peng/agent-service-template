-- Review only. Captured on an empty disposable PostgreSQL instance. Do not run directly.

-- Domain agentscope

CREATE SCHEMA "agentscope";

-- Revision 0001_initial

CREATE TABLE agentscope.alembic_version (
	version_num VARCHAR(32) NOT NULL,
	CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

CREATE TABLE agents (
	user_id VARCHAR(255) NOT NULL,
	source VARCHAR(16) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_agents_created_at ON agents (created_at);

CREATE INDEX ix_agents_source ON agents (source);

CREATE INDEX ix_agents_updated_at ON agents (updated_at);

CREATE INDEX ix_agents_user_id ON agents (user_id);

CREATE INDEX ix_agents_user_source ON agents (user_id, source);

CREATE TABLE credentials (
	user_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_credentials_created_at ON credentials (created_at);

CREATE INDEX ix_credentials_updated_at ON credentials (updated_at);

CREATE INDEX ix_credentials_user_id ON credentials (user_id);

CREATE TABLE knowledge_bases (
	user_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_knowledge_bases_created_at ON knowledge_bases (created_at);

CREATE INDEX ix_knowledge_bases_updated_at ON knowledge_bases (updated_at);

CREATE INDEX ix_knowledge_bases_user_id ON knowledge_bases (user_id);

CREATE TABLE messages (
	session_id VARCHAR(255) NOT NULL,
	msg_id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (session_id, msg_id)
);

CREATE INDEX ix_messages_session_created ON messages (session_id, created_at);

CREATE TABLE schedules (
	user_id VARCHAR(255) NOT NULL,
	agent_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_schedules_agent_id ON schedules (agent_id);

CREATE INDEX ix_schedules_created_at ON schedules (created_at);

CREATE INDEX ix_schedules_updated_at ON schedules (updated_at);

CREATE INDEX ix_schedules_user_id ON schedules (user_id);

CREATE TABLE sessions (
	user_id VARCHAR(255) NOT NULL,
	agent_id VARCHAR(255) NOT NULL,
	source VARCHAR(16) NOT NULL,
	source_schedule_id VARCHAR(255),
	team_id VARCHAR(255),
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_sessions_agent_id ON sessions (agent_id);

CREATE INDEX ix_sessions_created_at ON sessions (created_at);

CREATE INDEX ix_sessions_source ON sessions (source);

CREATE INDEX ix_sessions_source_schedule_id ON sessions (source_schedule_id);

CREATE INDEX ix_sessions_team_id ON sessions (team_id);

CREATE INDEX ix_sessions_updated_at ON sessions (updated_at);

CREATE INDEX ix_sessions_user_agent ON sessions (user_id, agent_id);

CREATE INDEX ix_sessions_user_id ON sessions (user_id);

CREATE TABLE teams (
	user_id VARCHAR(255) NOT NULL,
	session_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_teams_created_at ON teams (created_at);

CREATE INDEX ix_teams_updated_at ON teams (updated_at);

CREATE INDEX ix_teams_user_id ON teams (user_id);

CREATE TABLE knowledge_documents (
	user_id VARCHAR(255) NOT NULL,
	knowledge_base_id VARCHAR(255) NOT NULL,
	processing_node VARCHAR(128),
	status VARCHAR(16) NOT NULL,
	lease_expires_at TIMESTAMP WITHOUT TIME ZONE,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases (id) ON DELETE CASCADE
);

CREATE INDEX ix_kd_status_lease ON knowledge_documents (status, lease_expires_at);

CREATE INDEX ix_kd_user_kb ON knowledge_documents (user_id, knowledge_base_id);

CREATE INDEX ix_knowledge_documents_created_at ON knowledge_documents (created_at);

CREATE INDEX ix_knowledge_documents_knowledge_base_id ON knowledge_documents (knowledge_base_id);

CREATE INDEX ix_knowledge_documents_status ON knowledge_documents (status);

CREATE INDEX ix_knowledge_documents_updated_at ON knowledge_documents (updated_at);

CREATE INDEX ix_knowledge_documents_user_id ON knowledge_documents (user_id);

INSERT INTO agentscope.alembic_version (version_num) VALUES ('0001_initial') RETURNING agentscope.alembic_version.version_num;

-- Revision 0002_mcps_skills

CREATE TABLE mcps (
	user_id VARCHAR(255) NOT NULL,
	name VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_mcps_user_name UNIQUE (user_id, name)
);

CREATE INDEX ix_mcps_created_at ON mcps (created_at);

CREATE INDEX ix_mcps_updated_at ON mcps (updated_at);

CREATE INDEX ix_mcps_user_id ON mcps (user_id);

CREATE TABLE skills (
	user_id VARCHAR(255) NOT NULL,
	name VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_skills_user_name UNIQUE (user_id, name)
);

CREATE INDEX ix_skills_created_at ON skills (created_at);

CREATE INDEX ix_skills_updated_at ON skills (updated_at);

CREATE INDEX ix_skills_user_id ON skills (user_id);

UPDATE agentscope.alembic_version SET version_num='0002_mcps_skills' WHERE agentscope.alembic_version.version_num = '0001_initial';

-- Revision 0003_channels

CREATE TABLE channels (
	user_id VARCHAR(255) NOT NULL,
	platform_bot_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_channels_bot UNIQUE (platform_bot_id)
);

CREATE INDEX ix_channels_created_at ON channels (created_at);

CREATE INDEX ix_channels_updated_at ON channels (updated_at);

CREATE INDEX ix_channels_user_id ON channels (user_id);

UPDATE agentscope.alembic_version SET version_num='0003_channels' WHERE agentscope.alembic_version.version_num = '0002_mcps_skills';

-- Revision 0004_sops

CREATE TABLE sops (
	user_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_sops_created_at ON sops (created_at);

CREATE INDEX ix_sops_updated_at ON sops (updated_at);

CREATE INDEX ix_sops_user_id ON sops (user_id);

CREATE TABLE sop_runs (
	user_id VARCHAR(255) NOT NULL,
	sop_id VARCHAR(255) NOT NULL,
	phase VARCHAR(16) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_sop_runs_created_at ON sop_runs (created_at);

CREATE INDEX ix_sop_runs_updated_at ON sop_runs (updated_at);

CREATE INDEX ix_sop_runs_user_id ON sop_runs (user_id);

CREATE INDEX ix_sop_runs_sop_id ON sop_runs (sop_id);

CREATE INDEX ix_sop_runs_phase ON sop_runs (phase);

CREATE INDEX ix_sop_runs_user_sop ON sop_runs (user_id, sop_id);

CREATE INDEX ix_sop_runs_user_phase ON sop_runs (user_id, phase);

UPDATE agentscope.alembic_version SET version_num='0004_sops' WHERE agentscope.alembic_version.version_num = '0003_channels';

-- Revision 0005_voice_profiles

CREATE TABLE voice_profiles (
	user_id VARCHAR(255) NOT NULL,
	id VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_voice_profiles_created_at ON voice_profiles (created_at);

CREATE INDEX ix_voice_profiles_updated_at ON voice_profiles (updated_at);

CREATE INDEX ix_voice_profiles_user_id ON voice_profiles (user_id);

UPDATE agentscope.alembic_version SET version_num='0005_voice_profiles' WHERE agentscope.alembic_version.version_num = '0004_sops';

-- Grants from empty to 0005_voice_profiles

GRANT USAGE ON SCHEMA "agentscope" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "agentscope"."agents" TO "review_runtime";

GRANT SELECT ON TABLE "agentscope"."alembic_version" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "agentscope"."credentials" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agentscope"."messages" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agentscope"."sessions" TO "review_runtime";

-- Grants from 0004_sops to 0005_voice_profiles

-- Domain agent_app

CREATE SCHEMA "agent_app";

-- Revision 0001_runs

CREATE TABLE agent_app.alembic_version (
	version_num VARCHAR(32) NOT NULL,
	CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

CREATE TABLE agent_app.t_session (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_no VARCHAR(64) NOT NULL,
	context_head_run_id BIGINT,
	revision BIGINT DEFAULT '0' NOT NULL,
	CONSTRAINT pk_t_session PRIMARY KEY (id),
	CONSTRAINT ck_t_session_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_t_session_session_no UNIQUE (session_no)
);

COMMENT ON TABLE agent_app.t_session IS '会话控制记录';

COMMENT ON COLUMN agent_app.t_session.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_session.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_session.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_session.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_session.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_session.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_session.session_no IS '公开会话标识';

COMMENT ON COLUMN agent_app.t_session.context_head_run_id IS '当前成功上下文的运行行标识';

COMMENT ON COLUMN agent_app.t_session.revision IS '最后已提交事件序号';

CREATE TABLE agent_app.t_run (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_no VARCHAR(64) NOT NULL,
	input TEXT NOT NULL,
	input_msg_id VARCHAR(64) NOT NULL,
	queue_item_id VARCHAR(128),
	reply_ids JSONB NOT NULL,
	base_run_id BIGINT,
	retry_of_run_id BIGINT,
	success_state JSONB,
	status SMALLINT NOT NULL,
	error_code VARCHAR(64),
	error_message TEXT,
	finished_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_t_run PRIMARY KEY (id),
	CONSTRAINT ck_t_run_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT ck_t_run_status CHECK (status IN (1,2,3,4,5,6,7)),
	CONSTRAINT uk_t_run_run_no UNIQUE (run_no),
	CONSTRAINT uk_t_run_input_msg_id UNIQUE (input_msg_id)
);

CREATE UNIQUE INDEX uk_t_run_active ON agent_app.t_run (session_id) WHERE status IN (1, 2, 3);

CREATE INDEX idx_t_run_session_id_id ON agent_app.t_run (session_id, id);

COMMENT ON TABLE agent_app.t_run IS '每次受理的执行尝试';

COMMENT ON COLUMN agent_app.t_run.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_run.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_run.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_run.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_run.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_run.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_run.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.t_run.run_no IS '公开运行标识';

COMMENT ON COLUMN agent_app.t_run.input IS '本次输入';

COMMENT ON COLUMN agent_app.t_run.input_msg_id IS '输入消息标识';

COMMENT ON COLUMN agent_app.t_run.queue_item_id IS 'SDK 队列项标识';

COMMENT ON COLUMN agent_app.t_run.reply_ids IS '按顺序去重的回复标识';

COMMENT ON COLUMN agent_app.t_run.base_run_id IS '本次起点的运行行标识';

COMMENT ON COLUMN agent_app.t_run.retry_of_run_id IS '原尝试的运行行标识';

COMMENT ON COLUMN agent_app.t_run.success_state IS '成功确认时的完整 SDK 状态';

COMMENT ON COLUMN agent_app.t_run.status IS '运行状态编码';

COMMENT ON COLUMN agent_app.t_run.error_code IS '公开错误分类';

COMMENT ON COLUMN agent_app.t_run.error_message IS '可展示的错误原因';

COMMENT ON COLUMN agent_app.t_run.finished_at IS '运行结束时间';

CREATE TABLE agent_app.log_session_event (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	seq BIGINT NOT NULL,
	event_type VARCHAR(32) NOT NULL,
	payload JSONB NOT NULL,
	boot_id VARCHAR(64),
	source_entry_id VARCHAR(128),
	CONSTRAINT pk_log_session_event PRIMARY KEY (id),
	CONSTRAINT ck_log_session_event_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_log_session_event_seq UNIQUE (session_id, seq),
	CONSTRAINT uk_log_session_event_source UNIQUE (session_id, boot_id, source_entry_id)
);

COMMENT ON TABLE agent_app.log_session_event IS '已提交的可恢复会话事件';

COMMENT ON COLUMN agent_app.log_session_event.id IS '内部行标识';

COMMENT ON COLUMN agent_app.log_session_event.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.log_session_event.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.log_session_event.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.log_session_event.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.log_session_event.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.log_session_event.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.log_session_event.run_id IS '所属运行行标识';

COMMENT ON COLUMN agent_app.log_session_event.seq IS '会话内事件序号';

COMMENT ON COLUMN agent_app.log_session_event.event_type IS '公开事件类型';

COMMENT ON COLUMN agent_app.log_session_event.payload IS '事件增量及内容块关联';

COMMENT ON COLUMN agent_app.log_session_event.boot_id IS '来源进程启动标识';

COMMENT ON COLUMN agent_app.log_session_event.source_entry_id IS '来源事件标识';

INSERT INTO agent_app.alembic_version (version_num) VALUES ('0001_runs') RETURNING agent_app.alembic_version.version_num;

-- Revision 0002_audit_defaults

ALTER TABLE agent_app.t_session ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE agent_app.t_session ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE agent_app.t_run ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE agent_app.t_run ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE agent_app.log_session_event ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE agent_app.log_session_event ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP;

UPDATE agent_app.alembic_version SET version_num='0002_audit_defaults' WHERE agent_app.alembic_version.version_num = '0001_runs';

-- Revision 0003_run_context

ALTER TABLE agent_app.t_run ADD COLUMN original_run_id BIGINT;

COMMENT ON COLUMN agent_app.t_run.original_run_id IS '原始运行行标识，空表示自身';

ALTER TABLE agent_app.t_run ADD COLUMN business_context JSONB;

COMMENT ON COLUMN agent_app.t_run.business_context IS '业务上下文';

WITH RECURSIVE origins(id, session_id, root_id) AS (
            SELECT r.id, r.session_id, r.id
            FROM agent_app.t_run r JOIN agent_app.t_session s ON s.id = r.session_id
            WHERE s.is_deleted = 0 AND r.retry_of_run_id IS NULL
            UNION ALL
            SELECT r.id, r.session_id, o.root_id
            FROM agent_app.t_run r JOIN origins o
              ON r.retry_of_run_id = o.id AND r.session_id = o.session_id
        )
        UPDATE agent_app.t_run AS target SET original_run_id = o.root_id
        FROM origins o WHERE target.id = o.id AND o.id <> o.root_id;

SELECT 1 FROM agent_app.t_run r JOIN agent_app.t_session s ON s.id = r.session_id
        WHERE s.is_deleted = 0 AND r.retry_of_run_id IS NOT NULL AND r.original_run_id IS NULL
        LIMIT 1;

UPDATE agent_app.alembic_version SET version_num='0003_run_context' WHERE agent_app.alembic_version.version_num = '0002_audit_defaults';

-- Revision 0004_run_results

ALTER TABLE agent_app.t_run ADD COLUMN output_type TEXT;

COMMENT ON COLUMN agent_app.t_run.output_type IS '本次选择的输出类型名';

ALTER TABLE agent_app.t_run ADD COLUMN structured_output JSONB;

COMMENT ON COLUMN agent_app.t_run.structured_output IS '成功交付的结构化终稿';

UPDATE agent_app.alembic_version SET version_num='0004_run_results' WHERE agent_app.alembic_version.version_num = '0003_run_context';

-- Revision 0005_context_fragments

CREATE TABLE agent_app.t_context_fragment (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	ref VARCHAR(64) NOT NULL,
	part_no INTEGER NOT NULL,
	start_at INTEGER NOT NULL,
	length INTEGER NOT NULL,
	kind VARCHAR(4) NOT NULL,
	payload TEXT NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_t_context_fragment_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_t_context_fragment_part UNIQUE (session_id, run_id, ref, part_no),
	CONSTRAINT ck_t_context_fragment_position CHECK (part_no >= 0 AND start_at >= 0 AND length >= 0),
	CONSTRAINT ck_t_context_fragment_kind CHECK (kind IN ('text', 'json'))
);

COMMENT ON TABLE agent_app.t_context_fragment IS '成功运行卸载的上下文片段';

COMMENT ON COLUMN agent_app.t_context_fragment.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_context_fragment.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_context_fragment.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_context_fragment.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_context_fragment.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_context_fragment.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_context_fragment.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.t_context_fragment.run_id IS '写入运行行标识';

COMMENT ON COLUMN agent_app.t_context_fragment.ref IS '内部引用';

COMMENT ON COLUMN agent_app.t_context_fragment.part_no IS '片段序号';

COMMENT ON COLUMN agent_app.t_context_fragment.start_at IS '起始位置';

COMMENT ON COLUMN agent_app.t_context_fragment.length IS '字符或记录数';

COMMENT ON COLUMN agent_app.t_context_fragment.kind IS '片段类型';

COMMENT ON COLUMN agent_app.t_context_fragment.payload IS '获准的单条记录或文本段';

CREATE INDEX idx_t_context_fragment_session_id_id ON agent_app.t_context_fragment (session_id, id);

UPDATE agent_app.alembic_version SET version_num='0005_context_fragments' WHERE agent_app.alembic_version.version_num = '0004_run_results';

-- Revision 0005_session_access

ALTER TABLE agent_app.t_session ADD COLUMN owner_kind VARCHAR(16);

COMMENT ON COLUMN agent_app.t_session.owner_kind IS '归属类别';

ALTER TABLE agent_app.t_session ADD COLUMN owner_id VARCHAR(255);

COMMENT ON COLUMN agent_app.t_session.owner_id IS '稳定用户标识';

ALTER TABLE agent_app.t_session ADD CONSTRAINT ck_t_session_owner CHECK ((owner_kind IS NULL AND owner_id IS NULL) OR (owner_kind IS NOT NULL AND owner_id IS NOT NULL AND owner_kind IN ('user','development') AND length(owner_id) BETWEEN 1 AND 255));

CREATE INDEX idx_t_session_owner_updated ON agent_app.t_session (created_by, owner_kind, owner_id, is_deleted, updated_at, id);

ALTER TABLE agent_app.t_run ADD COLUMN access_manifest JSONB;

COMMENT ON COLUMN agent_app.t_run.access_manifest IS '成功状态复用所需的授权依据';

INSERT INTO agent_app.alembic_version (version_num) VALUES ('0005_session_access') RETURNING agent_app.alembic_version.version_num;

-- Revision 0006_context_fragments

DELETE FROM agent_app.alembic_version WHERE agent_app.alembic_version.version_num = '0005_session_access';

UPDATE agent_app.alembic_version SET version_num='0006_context_fragments' WHERE agent_app.alembic_version.version_num = '0005_context_fragments';

-- Revision 0007_run_observation

ALTER TABLE agent_app.t_run ADD COLUMN internal_reason VARCHAR(64);

COMMENT ON COLUMN agent_app.t_run.internal_reason IS '私有终态原因';

ALTER TABLE agent_app.t_run ADD CONSTRAINT ck_t_run_internal_reason CHECK (internal_reason IS NULL OR internal_reason = 'budget_exceeded');

CREATE TABLE agent_app.t_run_observation (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	revision BIGINT NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE NOT NULL,
	finished_at TIMESTAMP WITH TIME ZONE,
	duration_ms BIGINT,
	input_tokens BIGINT,
	output_tokens BIGINT,
	app_name VARCHAR(255) NOT NULL,
	app_version VARCHAR(255),
	agent_id VARCHAR(64) NOT NULL,
	template_version VARCHAR(255),
	token_limit BIGINT,
	model_calls BIGINT NOT NULL,
	usage_state VARCHAR(16) NOT NULL,
	details_complete BOOLEAN NOT NULL,
	CONSTRAINT pk_t_run_observation PRIMARY KEY (id),
	CONSTRAINT ck_t_run_observation_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT ck_t_run_observation_measurement CHECK (revision >= 0 AND duration_ms >= 0 AND input_tokens >= 0 AND output_tokens >= 0),
	CONSTRAINT uk_t_run_observation_run_id UNIQUE (run_id),
	CONSTRAINT ck_t_run_observation_counts CHECK (token_limit > 0 AND model_calls >= 0),
	CONSTRAINT ck_t_run_observation_usage CHECK (usage_state IN ('none','unknown','partial','complete'))
);

CREATE INDEX idx_t_run_observation_session_id_id ON agent_app.t_run_observation (session_id, id);

COMMENT ON TABLE agent_app.t_run_observation IS '运行用量和耗时汇总';

COMMENT ON COLUMN agent_app.t_run_observation.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_run_observation.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_run_observation.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_run_observation.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_run_observation.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_run_observation.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_run_observation.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.t_run_observation.run_id IS '所属运行行标识';

COMMENT ON COLUMN agent_app.t_run_observation.revision IS '快照修订号';

COMMENT ON COLUMN agent_app.t_run_observation.started_at IS '开始时间';

COMMENT ON COLUMN agent_app.t_run_observation.finished_at IS '结束时间';

COMMENT ON COLUMN agent_app.t_run_observation.duration_ms IS '耗时毫秒';

COMMENT ON COLUMN agent_app.t_run_observation.input_tokens IS '已知输入用量';

COMMENT ON COLUMN agent_app.t_run_observation.output_tokens IS '已知输出用量';

COMMENT ON COLUMN agent_app.t_run_observation.app_name IS '应用名称';

COMMENT ON COLUMN agent_app.t_run_observation.app_version IS '应用版本';

COMMENT ON COLUMN agent_app.t_run_observation.agent_id IS 'Agent 标识';

COMMENT ON COLUMN agent_app.t_run_observation.template_version IS '模板基线';

COMMENT ON COLUMN agent_app.t_run_observation.token_limit IS '本次运行的有效用量上限';

COMMENT ON COLUMN agent_app.t_run_observation.model_calls IS '模型请求数';

COMMENT ON COLUMN agent_app.t_run_observation.usage_state IS '用量完整性';

COMMENT ON COLUMN agent_app.t_run_observation.details_complete IS '步骤明细是否完整';

CREATE TABLE agent_app.log_run_step (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	revision BIGINT NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE NOT NULL,
	finished_at TIMESTAMP WITH TIME ZONE,
	duration_ms BIGINT,
	input_tokens BIGINT,
	output_tokens BIGINT,
	step_id VARCHAR(128) NOT NULL,
	parent_step_id VARCHAR(128),
	kind VARCHAR(64) NOT NULL,
	seq BIGINT NOT NULL,
	status VARCHAR(32) NOT NULL,
	reason VARCHAR(64),
	first_response_ms BIGINT,
	resources JSONB,
	CONSTRAINT pk_log_run_step PRIMARY KEY (id),
	CONSTRAINT ck_log_run_step_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT ck_log_run_step_measurement CHECK (revision >= 0 AND duration_ms >= 0 AND input_tokens >= 0 AND output_tokens >= 0),
	CONSTRAINT uk_log_run_step_identity UNIQUE (run_id, step_id),
	CONSTRAINT ck_log_run_step_counts CHECK (seq >= 0 AND first_response_ms >= 0)
);

CREATE INDEX idx_log_run_step_session_id_id ON agent_app.log_run_step (session_id, id);

CREATE INDEX idx_log_run_step_run_id_seq ON agent_app.log_run_step (run_id, seq);

COMMENT ON TABLE agent_app.log_run_step IS '运行内模型请求和其他步骤';

COMMENT ON COLUMN agent_app.log_run_step.id IS '内部行标识';

COMMENT ON COLUMN agent_app.log_run_step.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.log_run_step.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.log_run_step.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.log_run_step.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.log_run_step.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.log_run_step.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.log_run_step.run_id IS '所属运行行标识';

COMMENT ON COLUMN agent_app.log_run_step.revision IS '快照修订号';

COMMENT ON COLUMN agent_app.log_run_step.started_at IS '开始时间';

COMMENT ON COLUMN agent_app.log_run_step.finished_at IS '结束时间';

COMMENT ON COLUMN agent_app.log_run_step.duration_ms IS '耗时毫秒';

COMMENT ON COLUMN agent_app.log_run_step.input_tokens IS '已知输入用量';

COMMENT ON COLUMN agent_app.log_run_step.output_tokens IS '已知输出用量';

COMMENT ON COLUMN agent_app.log_run_step.step_id IS '步骤或调用标识';

COMMENT ON COLUMN agent_app.log_run_step.parent_step_id IS '上级步骤或调用标识';

COMMENT ON COLUMN agent_app.log_run_step.kind IS '步骤类型';

COMMENT ON COLUMN agent_app.log_run_step.seq IS '运行内序号';

COMMENT ON COLUMN agent_app.log_run_step.status IS '步骤状态';

COMMENT ON COLUMN agent_app.log_run_step.reason IS '安全原因分类';

COMMENT ON COLUMN agent_app.log_run_step.first_response_ms IS '首次有效响应耗时毫秒';

COMMENT ON COLUMN agent_app.log_run_step.resources IS '实际资源标识与版本';

CREATE TABLE agent_app.log_tool_audit (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	app_name VARCHAR(255) NOT NULL,
	app_version VARCHAR(255),
	agent_id VARCHAR(64) NOT NULL,
	run_no VARCHAR(64) NOT NULL,
	invocation_id VARCHAR(128) NOT NULL,
	owner_kind VARCHAR(16) NOT NULL,
	owner_id VARCHAR(255) NOT NULL,
	initiator VARCHAR(32) NOT NULL,
	tool_name VARCHAR(255),
	source VARCHAR(64) NOT NULL,
	service_name VARCHAR(255),
	service_version VARCHAR(255),
	tool_version VARCHAR(255),
	skill_name VARCHAR(255),
	skill_release VARCHAR(255),
	script VARCHAR(4096),
	"authorization" VARCHAR(16) NOT NULL,
	basis VARCHAR(255),
	dispatch VARCHAR(16) NOT NULL,
	outcome VARCHAR(16) NOT NULL,
	reason VARCHAR(64),
	duration_ms BIGINT,
	request_id VARCHAR(255),
	upstream_state VARCHAR(64),
	action VARCHAR(255),
	object_type VARCHAR(255),
	object_id VARCHAR(255),
	policy_id VARCHAR(255),
	business_no VARCHAR(255),
	CONSTRAINT pk_log_tool_audit PRIMARY KEY (id),
	CONSTRAINT ck_log_tool_audit_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_log_tool_audit_identity UNIQUE (created_by, invocation_id),
	CONSTRAINT ck_log_tool_audit_owner CHECK (owner_kind IN ('user','development')),
	CONSTRAINT ck_log_tool_audit_authorization CHECK ("authorization" IN ('not_checked','allowed','denied','unavailable')),
	CONSTRAINT ck_log_tool_audit_dispatch CHECK (dispatch IN ('not_sent','uncertain','dispatched')),
	CONSTRAINT ck_log_tool_audit_outcome CHECK (outcome IN ('pending','not_executed','success','failed','unknown')),
	CONSTRAINT ck_log_tool_audit_duration CHECK (duration_ms >= 0)
);

CREATE INDEX idx_log_tool_audit_run ON agent_app.log_tool_audit (created_by, run_no, id);

COMMENT ON TABLE agent_app.log_tool_audit IS '独立保留的受限工具调用审计';

COMMENT ON COLUMN agent_app.log_tool_audit.id IS '内部行标识';

COMMENT ON COLUMN agent_app.log_tool_audit.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.log_tool_audit.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.log_tool_audit.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.log_tool_audit.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.log_tool_audit.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.log_tool_audit.app_name IS '应用名称';

COMMENT ON COLUMN agent_app.log_tool_audit.app_version IS '应用版本';

COMMENT ON COLUMN agent_app.log_tool_audit.agent_id IS 'Agent 标识';

COMMENT ON COLUMN agent_app.log_tool_audit.run_no IS '公开运行标识';

COMMENT ON COLUMN agent_app.log_tool_audit.invocation_id IS '调用标识';

COMMENT ON COLUMN agent_app.log_tool_audit.owner_kind IS '可信身份类型';

COMMENT ON COLUMN agent_app.log_tool_audit.owner_id IS '可信用户标识';

COMMENT ON COLUMN agent_app.log_tool_audit.initiator IS '调用发起方';

COMMENT ON COLUMN agent_app.log_tool_audit.tool_name IS '工具名';

COMMENT ON COLUMN agent_app.log_tool_audit.source IS '接入来源';

COMMENT ON COLUMN agent_app.log_tool_audit.service_name IS '服务名';

COMMENT ON COLUMN agent_app.log_tool_audit.service_version IS '服务版本';

COMMENT ON COLUMN agent_app.log_tool_audit.tool_version IS '工具版本';

COMMENT ON COLUMN agent_app.log_tool_audit.skill_name IS '技能名';

COMMENT ON COLUMN agent_app.log_tool_audit.skill_release IS '技能发布版本';

COMMENT ON COLUMN agent_app.log_tool_audit.script IS '脚本相对标识';

COMMENT ON COLUMN agent_app.log_tool_audit."authorization" IS '授权判定';

COMMENT ON COLUMN agent_app.log_tool_audit.basis IS '授权依据';

COMMENT ON COLUMN agent_app.log_tool_audit.dispatch IS '派发状态';

COMMENT ON COLUMN agent_app.log_tool_audit.outcome IS '执行结果';

COMMENT ON COLUMN agent_app.log_tool_audit.reason IS '安全原因分类';

COMMENT ON COLUMN agent_app.log_tool_audit.duration_ms IS '调用耗时毫秒';

COMMENT ON COLUMN agent_app.log_tool_audit.request_id IS '下游请求号';

COMMENT ON COLUMN agent_app.log_tool_audit.upstream_state IS '源端执行状态';

COMMENT ON COLUMN agent_app.log_tool_audit.action IS '操作类型';

COMMENT ON COLUMN agent_app.log_tool_audit.object_type IS '对象类型';

COMMENT ON COLUMN agent_app.log_tool_audit.object_id IS '对象标识';

COMMENT ON COLUMN agent_app.log_tool_audit.policy_id IS '授权规则标识';

COMMENT ON COLUMN agent_app.log_tool_audit.business_no IS '业务单号';

UPDATE agent_app.alembic_version SET version_num='0007_run_observation' WHERE agent_app.alembic_version.version_num = '0006_context_fragments';

-- Revision 0008_knowledge_delivery

ALTER TABLE agent_app.t_run ADD COLUMN knowledge_delivery JSONB;

COMMENT ON COLUMN agent_app.t_run.knowledge_delivery IS '已核验的正文、知识引用与私有来源';

UPDATE agent_app.alembic_version SET version_num='0008_knowledge_delivery' WHERE agent_app.alembic_version.version_num = '0007_run_observation';

-- Revision 0009_tool_confirmation

CREATE TABLE agent_app.t_tool_confirmation (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	confirmation_id VARCHAR(64) NOT NULL,
	invocation_id VARCHAR(128) NOT NULL,
	operation_id VARCHAR(128),
	requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	resolution VARCHAR(16) NOT NULL,
	resolved_at TIMESTAMP WITH TIME ZONE,
	invalid_reason VARCHAR(64),
	consumed_at TIMESTAMP WITH TIME ZONE,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	preview JSONB NOT NULL,
	binding_digest VARCHAR(64) NOT NULL,
	execution VARCHAR(16) NOT NULL,
	executed_at TIMESTAMP WITH TIME ZONE,
	result_summary JSONB,
	CONSTRAINT pk_t_tool_confirmation PRIMARY KEY (id),
	CONSTRAINT ck_t_tool_confirmation_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_t_tool_confirmation_created_by UNIQUE (created_by, confirmation_id),
	CONSTRAINT ck_t_tool_confirmation_deadline CHECK (expires_at > requested_at),
	CONSTRAINT ck_t_tool_confirmation_resolution CHECK (resolution IN ('pending','approved','rejected','expired','invalidated')),
	CONSTRAINT ck_t_tool_confirmation_resolved CHECK ((resolution = 'pending') = (resolved_at IS NULL)),
	CONSTRAINT ck_t_tool_confirmation_consumed CHECK (consumed_at IS NULL OR resolution = 'approved'),
	CONSTRAINT ck_t_tool_confirmation_execution CHECK (execution IN ('pending','not_sent','completed','rejected','failed','unknown'))
);

CREATE INDEX idx_t_tool_confirmation_run ON agent_app.t_tool_confirmation (session_id, run_id, id);

CREATE UNIQUE INDEX uk_t_tool_confirmation_pending ON agent_app.t_tool_confirmation (run_id) WHERE resolution = 'pending';

COMMENT ON TABLE agent_app.t_tool_confirmation IS '会话内的操作确认请求与执行历史';

COMMENT ON COLUMN agent_app.t_tool_confirmation.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_tool_confirmation.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_tool_confirmation.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_tool_confirmation.confirmation_id IS '确认请求标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.invocation_id IS '调用标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.operation_id IS '逻辑写入标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.requested_at IS '请求时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.expires_at IS '决定截止时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.resolution IS '请求状态';

COMMENT ON COLUMN agent_app.t_tool_confirmation.resolved_at IS '决定或失效时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.invalid_reason IS '未执行原因';

COMMENT ON COLUMN agent_app.t_tool_confirmation.consumed_at IS '消费同意时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.run_id IS '所属运行行标识';

COMMENT ON COLUMN agent_app.t_tool_confirmation.preview IS '公开操作摘要';

COMMENT ON COLUMN agent_app.t_tool_confirmation.binding_digest IS '调用绑定指纹';

COMMENT ON COLUMN agent_app.t_tool_confirmation.execution IS '执行事实';

COMMENT ON COLUMN agent_app.t_tool_confirmation.executed_at IS '源端执行时间';

COMMENT ON COLUMN agent_app.t_tool_confirmation.result_summary IS '公开结果摘要';

CREATE TABLE agent_app.log_tool_confirmation (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	confirmation_id VARCHAR(64) NOT NULL,
	invocation_id VARCHAR(128) NOT NULL,
	operation_id VARCHAR(128),
	requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	resolution VARCHAR(16) NOT NULL,
	resolved_at TIMESTAMP WITH TIME ZONE,
	invalid_reason VARCHAR(64),
	consumed_at TIMESTAMP WITH TIME ZONE,
	agent_id VARCHAR(64) NOT NULL,
	run_no VARCHAR(64) NOT NULL,
	owner_kind VARCHAR(16) NOT NULL,
	owner_id VARCHAR(255) NOT NULL,
	decider_kind VARCHAR(16),
	decider_id VARCHAR(255),
	action VARCHAR(255),
	CONSTRAINT pk_log_tool_confirmation PRIMARY KEY (id),
	CONSTRAINT ck_log_tool_confirmation_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_log_tool_confirmation_created_by UNIQUE (created_by, confirmation_id),
	CONSTRAINT ck_log_tool_confirmation_deadline CHECK (expires_at > requested_at),
	CONSTRAINT ck_log_tool_confirmation_resolution CHECK (resolution IN ('pending','approved','rejected','expired','invalidated')),
	CONSTRAINT ck_log_tool_confirmation_resolved CHECK ((resolution = 'pending') = (resolved_at IS NULL)),
	CONSTRAINT ck_log_tool_confirmation_consumed CHECK (consumed_at IS NULL OR resolution = 'approved'),
	CONSTRAINT ck_log_tool_confirmation_owner CHECK (owner_kind IN ('user','development')),
	CONSTRAINT ck_log_tool_confirmation_decider CHECK ((resolution IN ('approved','rejected') AND decider_kind IS NOT NULL AND decider_id IS NOT NULL AND decider_kind=owner_kind AND decider_id=owner_id) OR (resolution NOT IN ('approved','rejected') AND decider_kind IS NULL AND decider_id IS NULL))
);

CREATE INDEX idx_log_tool_confirmation_invocation ON agent_app.log_tool_confirmation (created_by, invocation_id, id);

COMMENT ON TABLE agent_app.log_tool_confirmation IS '独立保留的操作确认审计';

COMMENT ON COLUMN agent_app.log_tool_confirmation.id IS '内部行标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.log_tool_confirmation.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.log_tool_confirmation.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.log_tool_confirmation.confirmation_id IS '确认请求标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.invocation_id IS '调用标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.operation_id IS '逻辑写入标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.requested_at IS '请求时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.expires_at IS '决定截止时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.resolution IS '请求状态';

COMMENT ON COLUMN agent_app.log_tool_confirmation.resolved_at IS '决定或失效时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.invalid_reason IS '未执行原因';

COMMENT ON COLUMN agent_app.log_tool_confirmation.consumed_at IS '消费同意时间';

COMMENT ON COLUMN agent_app.log_tool_confirmation.agent_id IS 'Agent 标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.run_no IS '公开运行标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.owner_kind IS '归属类型';

COMMENT ON COLUMN agent_app.log_tool_confirmation.owner_id IS '归属主体';

COMMENT ON COLUMN agent_app.log_tool_confirmation.decider_kind IS '决定人类型';

COMMENT ON COLUMN agent_app.log_tool_confirmation.decider_id IS '决定人标识';

COMMENT ON COLUMN agent_app.log_tool_confirmation.action IS '审核后的动作标识';

CREATE TABLE agent_app.t_write_operation (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	original_run_id BIGINT NOT NULL,
	key_digest VARCHAR(64) NOT NULL,
	operation_id VARCHAR(128) NOT NULL,
	source_ref VARCHAR(255) NOT NULL,
	rule_ref VARCHAR(255) NOT NULL,
	bound_digest VARCHAR(64),
	state VARCHAR(16) NOT NULL,
	last_invocation_id VARCHAR(128),
	last_run_id BIGINT,
	upstream_state VARCHAR(64),
	evidence_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_t_write_operation PRIMARY KEY (id),
	CONSTRAINT ck_t_write_operation_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_t_write_operation_key UNIQUE (created_by, session_id, original_run_id, key_digest),
	CONSTRAINT uk_t_write_operation_identity UNIQUE (created_by, operation_id),
	CONSTRAINT ck_t_write_operation_state CHECK (state IN ('unsent','armed','completed','rejected','unknown'))
);

CREATE INDEX idx_t_write_operation_session ON agent_app.t_write_operation (session_id, original_run_id);

CREATE INDEX idx_t_write_operation_invocation ON agent_app.t_write_operation (created_by, last_invocation_id);

COMMENT ON TABLE agent_app.t_write_operation IS '原始提问下可核实的业务写入';

COMMENT ON COLUMN agent_app.t_write_operation.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_write_operation.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_write_operation.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_write_operation.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_write_operation.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_write_operation.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_write_operation.session_id IS '所属会话行标识';

COMMENT ON COLUMN agent_app.t_write_operation.original_run_id IS '原始运行行标识';

COMMENT ON COLUMN agent_app.t_write_operation.key_digest IS '业务键指纹';

COMMENT ON COLUMN agent_app.t_write_operation.operation_id IS '逻辑写入标识';

COMMENT ON COLUMN agent_app.t_write_operation.source_ref IS '可信来源引用';

COMMENT ON COLUMN agent_app.t_write_operation.rule_ref IS '回执规则引用';

COMMENT ON COLUMN agent_app.t_write_operation.bound_digest IS '登记内容指纹';

COMMENT ON COLUMN agent_app.t_write_operation.state IS '写入状态';

COMMENT ON COLUMN agent_app.t_write_operation.last_invocation_id IS '最近预留调用';

COMMENT ON COLUMN agent_app.t_write_operation.last_run_id IS '最近预留运行';

COMMENT ON COLUMN agent_app.t_write_operation.upstream_state IS '源端执行状态';

COMMENT ON COLUMN agent_app.t_write_operation.evidence_at IS '核实时间';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN operation_id VARCHAR(128);

COMMENT ON COLUMN agent_app.log_tool_audit.operation_id IS '逻辑写入标识';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN original_run_no VARCHAR(64);

COMMENT ON COLUMN agent_app.log_tool_audit.original_run_no IS '原始运行标识';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN effect VARCHAR(16);

COMMENT ON COLUMN agent_app.log_tool_audit.effect IS '读写属性';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN confirmation_mode VARCHAR(16);

COMMENT ON COLUMN agent_app.log_tool_audit.confirmation_mode IS '确认策略';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN dispatch_reserved_at TIMESTAMP WITH TIME ZONE;

COMMENT ON COLUMN agent_app.log_tool_audit.dispatch_reserved_at IS '派发预留时间';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN evidence_source VARCHAR(64);

COMMENT ON COLUMN agent_app.log_tool_audit.evidence_source IS '执行证据来源';

ALTER TABLE agent_app.log_tool_audit ADD COLUMN related_invocation_id VARCHAR(128);

COMMENT ON COLUMN agent_app.log_tool_audit.related_invocation_id IS '核实目标调用标识';

ALTER TABLE agent_app.log_tool_audit ADD CONSTRAINT ck_log_tool_audit_effect CHECK (effect IN ('read','write'));

ALTER TABLE agent_app.log_tool_audit ADD CONSTRAINT ck_log_tool_audit_mode CHECK (confirmation_mode IN ('direct','confirm'));

CREATE INDEX idx_log_tool_audit_operation ON agent_app.log_tool_audit (created_by, operation_id);

UPDATE agent_app.alembic_version SET version_num='0009_tool_confirmation' WHERE agent_app.alembic_version.version_num = '0008_knowledge_delivery';

-- Revision 0010_embedded_mcp_service

CREATE TABLE agent_app.t_mcp_confirmation_jti (
	created_by VARCHAR(64) NOT NULL,
	issuer VARCHAR(255) NOT NULL,
	audience VARCHAR(255) NOT NULL,
	jti VARCHAR(255) NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	consumed_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	CONSTRAINT pk_t_mcp_confirmation_jti PRIMARY KEY (created_by, issuer, audience, jti)
);

CREATE INDEX idx_t_mcp_confirmation_jti_expires ON agent_app.t_mcp_confirmation_jti (created_by, expires_at);

COMMENT ON TABLE agent_app.t_mcp_confirmation_jti IS '内置 MCP 写确认凭证一次性防重放记录';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.issuer IS '确认凭证签发方';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.audience IS '目标服务受众';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.jti IS '确认凭证唯一标识';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.expires_at IS '接受窗口截止时间';

COMMENT ON COLUMN agent_app.t_mcp_confirmation_jti.consumed_at IS '原子消费时间';

ALTER TABLE agent_app.log_tool_audit DROP CONSTRAINT ck_log_tool_audit_owner;

ALTER TABLE agent_app.log_tool_audit ADD CONSTRAINT ck_log_tool_audit_owner CHECK (owner_kind IN ('user','development','service'));

UPDATE agent_app.alembic_version SET version_num='0010_embedded_mcp_service' WHERE agent_app.alembic_version.version_num = '0009_tool_confirmation';

-- Revision 0011_native_thinking

CREATE TABLE agent_app.t_thinking_segment (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	run_id BIGINT NOT NULL,
	reply_id VARCHAR(128) NOT NULL,
	block_index INTEGER NOT NULL,
	start_seq BIGINT NOT NULL,
	end_seq BIGINT,
	duration_ms BIGINT,
	proof VARCHAR(132),
	through BIGINT NOT NULL,
	byte_count BIGINT NOT NULL,
	expires_at BIGINT NOT NULL,
	cleaned_seq BIGINT,
	CONSTRAINT pk_t_thinking_segment PRIMARY KEY (id),
	CONSTRAINT ck_t_thinking_segment_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_thinking_segment_block UNIQUE (run_id, reply_id, block_index),
	FOREIGN KEY(run_id) REFERENCES agent_app.t_run (id)
);

CREATE INDEX idx_thinking_session ON agent_app.t_thinking_segment (session_id, start_seq);

CREATE INDEX idx_thinking_expiry ON agent_app.t_thinking_segment (expires_at, id) WHERE cleaned_seq IS NULL;

COMMENT ON TABLE agent_app.t_thinking_segment IS '获准原生推理段及保留期限';

COMMENT ON COLUMN agent_app.t_thinking_segment.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_thinking_segment.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_thinking_segment.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_thinking_segment.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_thinking_segment.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_thinking_segment.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_thinking_segment.session_id IS '所属会话';

COMMENT ON COLUMN agent_app.t_thinking_segment.run_id IS '所属运行';

COMMENT ON COLUMN agent_app.t_thinking_segment.reply_id IS '回复';

COMMENT ON COLUMN agent_app.t_thinking_segment.block_index IS '分段编号';

COMMENT ON COLUMN agent_app.t_thinking_segment.start_seq IS '开始序号';

COMMENT ON COLUMN agent_app.t_thinking_segment.end_seq IS '正常结束序号';

COMMENT ON COLUMN agent_app.t_thinking_segment.duration_ms IS '有效耗时';

COMMENT ON COLUMN agent_app.t_thinking_segment.proof IS '本次核验请求指纹和策略版本';

COMMENT ON COLUMN agent_app.t_thinking_segment.through IS '最后提交的批号';

COMMENT ON COLUMN agent_app.t_thinking_segment.byte_count IS '正文总字节';

COMMENT ON COLUMN agent_app.t_thinking_segment.expires_at IS '到期 UTC 毫秒';

COMMENT ON COLUMN agent_app.t_thinking_segment.cleaned_seq IS '已清理的最大事件序号';

CREATE TABLE agent_app.t_thinking_part (
	id BIGSERIAL NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
	created_by VARCHAR(64) NOT NULL,
	updated_by VARCHAR(64) NOT NULL,
	is_deleted SMALLINT DEFAULT '0' NOT NULL,
	session_id BIGINT NOT NULL,
	segment_id BIGINT NOT NULL,
	n BIGINT NOT NULL,
	seq BIGINT NOT NULL,
	text TEXT NOT NULL,
	byte_count INTEGER NOT NULL,
	CONSTRAINT pk_t_thinking_part PRIMARY KEY (id),
	CONSTRAINT ck_t_thinking_part_deleted CHECK (is_deleted IN (0,1)),
	CONSTRAINT uk_thinking_segment_part UNIQUE (segment_id, n),
	CONSTRAINT uk_thinking_session_seq UNIQUE (session_id, seq),
	FOREIGN KEY(segment_id) REFERENCES agent_app.t_thinking_segment (id) ON DELETE CASCADE
);

COMMENT ON TABLE agent_app.t_thinking_part IS '可单独清理的思考正文批次';

COMMENT ON COLUMN agent_app.t_thinking_part.id IS '内部行标识';

COMMENT ON COLUMN agent_app.t_thinking_part.created_at IS '创建时间';

COMMENT ON COLUMN agent_app.t_thinking_part.updated_at IS '最后修改时间';

COMMENT ON COLUMN agent_app.t_thinking_part.created_by IS '创建应用';

COMMENT ON COLUMN agent_app.t_thinking_part.updated_by IS '修改应用';

COMMENT ON COLUMN agent_app.t_thinking_part.is_deleted IS '逻辑删除标志';

COMMENT ON COLUMN agent_app.t_thinking_part.session_id IS '所属会话';

COMMENT ON COLUMN agent_app.t_thinking_part.segment_id IS '思考段';

COMMENT ON COLUMN agent_app.t_thinking_part.n IS '连续批号';

COMMENT ON COLUMN agent_app.t_thinking_part.seq IS '会话事件序号';

COMMENT ON COLUMN agent_app.t_thinking_part.text IS '限时正文';

COMMENT ON COLUMN agent_app.t_thinking_part.byte_count IS 'UTF-8 字节数';

CREATE INDEX idx_session_projection ON agent_app.log_session_event (session_id, seq) WHERE event_type NOT IN ('thinking.part.v1', 'thinking.delta');

UPDATE agent_app.log_session_event SET payload =
        payload || jsonb_build_object('restricted_delivery', true, 'requires_reuse', true)
        WHERE event_type='run.accepted' AND run_id IN
        (SELECT run_id FROM agent_app.log_session_event WHERE event_type='thinking.delta'
        AND payload->>'restricted_delivery'='true');

UPDATE agent_app.alembic_version SET version_num='0011_native_thinking' WHERE agent_app.alembic_version.version_num = '0010_embedded_mcp_service';

-- Grants from empty to 0011_native_thinking

GRANT USAGE ON SCHEMA "agent_app" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."log_run_step_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."log_session_event_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."log_tool_audit_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."log_tool_confirmation_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_context_fragment_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_run_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_run_observation_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_session_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_part_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_segment_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_tool_confirmation_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_write_operation_id_seq" TO "review_runtime";

GRANT SELECT ON TABLE "agent_app"."alembic_version" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."log_run_step" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."log_session_event" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "agent_app"."log_tool_audit" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "agent_app"."log_tool_confirmation" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_context_fragment" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_mcp_confirmation_jti" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_run" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_run_observation" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_session" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_thinking_part" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_thinking_segment" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_tool_confirmation" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_write_operation" TO "review_runtime";

-- Grants from 0009_tool_confirmation to 0011_native_thinking

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_part_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_segment_id_seq" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_mcp_confirmation_jti" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_thinking_part" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_thinking_segment" TO "review_runtime";

-- Grants from 0010_embedded_mcp_service to 0011_native_thinking

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_part_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "agent_app"."t_thinking_segment_id_seq" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "agent_app"."t_thinking_part" TO "review_runtime";

GRANT DELETE, INSERT, SELECT, UPDATE ON TABLE "agent_app"."t_thinking_segment" TO "review_runtime";

-- Domain light_app

CREATE SCHEMA "light_app";

-- Revision light_0001

CREATE TABLE light_app.alembic_version (
	version_num VARCHAR(32) NOT NULL,
	CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

CREATE TABLE light_app.member (
	id BIGSERIAL NOT NULL,
	username VARCHAR(30) NOT NULL,
	display_name VARCHAR(30) NOT NULL,
	password_hash TEXT NOT NULL,
	enabled BOOLEAN DEFAULT true NOT NULL,
	session_version BIGINT DEFAULT '1' NOT NULL,
	failed_attempts INTEGER DEFAULT '0' NOT NULL,
	last_failure_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	UNIQUE (username)
);

CREATE TABLE light_app.role (
	id BIGSERIAL NOT NULL,
	key VARCHAR(100) NOT NULL,
	name VARCHAR(30) NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (key)
);

CREATE TABLE light_app.application_audit (
	id BIGSERIAL NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	request_id VARCHAR(64) NOT NULL,
	app_id TEXT NOT NULL,
	environment TEXT NOT NULL,
	action TEXT NOT NULL,
	actor_id BIGINT,
	target_id BIGINT,
	status INTEGER NOT NULL,
	changes JSON,
	run_id TEXT,
	invocation_id TEXT,
	PRIMARY KEY (id)
);

CREATE TABLE light_app.member_role (
	member_id BIGINT NOT NULL,
	role_id BIGINT NOT NULL,
	PRIMARY KEY (member_id, role_id),
	FOREIGN KEY(member_id) REFERENCES light_app.member (id),
	FOREIGN KEY(role_id) REFERENCES light_app.role (id)
);

CREATE TABLE light_app.role_permission (
	role_id BIGINT NOT NULL,
	code TEXT NOT NULL,
	PRIMARY KEY (role_id, code),
	FOREIGN KEY(role_id) REFERENCES light_app.role (id)
);

CREATE TABLE light_app.login_session (
	token_hash VARCHAR(64) NOT NULL,
	session_ref VARCHAR(36) NOT NULL,
	app_id TEXT NOT NULL,
	environment TEXT NOT NULL,
	channel TEXT NOT NULL,
	member_id BIGINT NOT NULL,
	session_version BIGINT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (token_hash),
	UNIQUE (session_ref),
	FOREIGN KEY(member_id) REFERENCES light_app.member (id)
);

INSERT INTO light_app.role (key, name) VALUES ('admin'::VARCHAR, '超级管理员'::VARCHAR) RETURNING light_app.role.id;

INSERT INTO light_app.role_permission (role_id, code) VALUES (1::BIGINT, '*:*:*'::VARCHAR);

INSERT INTO light_app.role (key, name) VALUES ('member-manager'::VARCHAR, '成员管理员'::VARCHAR) RETURNING light_app.role.id;

INSERT INTO light_app.role_permission (role_id, code) VALUES (2::BIGINT, 'system:user:list'::VARCHAR);

INSERT INTO light_app.role_permission (role_id, code) VALUES (2::BIGINT, 'system:user:add'::VARCHAR);

INSERT INTO light_app.role_permission (role_id, code) VALUES (2::BIGINT, 'system:user:edit'::VARCHAR);

INSERT INTO light_app.role_permission (role_id, code) VALUES (2::BIGINT, 'system:user:status'::VARCHAR);

INSERT INTO light_app.role (key, name) VALUES ('role-manager'::VARCHAR, '角色管理员'::VARCHAR) RETURNING light_app.role.id;

INSERT INTO light_app.role_permission (role_id, code) VALUES (3::BIGINT, 'system:role:list'::VARCHAR);

INSERT INTO light_app.role_permission (role_id, code) VALUES (3::BIGINT, 'system:role:add'::VARCHAR);

INSERT INTO light_app.role_permission (role_id, code) VALUES (3::BIGINT, 'system:role:edit'::VARCHAR);

INSERT INTO light_app.alembic_version (version_num) VALUES ('light_0001') RETURNING light_app.alembic_version.version_num;

-- Revision light_0002

CREATE TABLE light_app.xinjing_identity (
	id BIGSERIAL NOT NULL,
	issuer TEXT NOT NULL,
	subject TEXT NOT NULL,
	first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
	member_id BIGINT,
	PRIMARY KEY (id),
	UNIQUE (issuer, subject),
	UNIQUE (member_id),
	FOREIGN KEY(member_id) REFERENCES light_app.member (id)
);

UPDATE light_app.alembic_version SET version_num='light_0002' WHERE light_app.alembic_version.version_num = 'light_0001';

-- Revision light_0003

LOCK TABLE light_app.member IN ACCESS EXCLUSIVE MODE;

SELECT seqincrement=1 AND NOT seqcycle AND seqmin=1 AND seqcache=1
        FROM pg_sequence WHERE seqrelid=pg_get_serial_sequence('light_app.member','id')::regclass
        AND seqrelid='light_app.member_id_seq'::regclass;

SELECT last_value + is_called::int FROM light_app.member_id_seq;

SELECT max(id) FROM light_app.member;

-- If max(id) is non-null, require next_id > max(id) and a valid administrator:
-- SELECT EXISTS (SELECT FROM light_app.member m JOIN light_app.member_role mr ON mr.member_id=m.id
--                WHERE m.id=1 AND m.enabled AND mr.role_id=1);
-- Only if next_id = 1 on an empty table. Never rewind an existing sequence.
ALTER SEQUENCE light_app.member_id_seq RESTART WITH 2;

UPDATE light_app.alembic_version SET version_num='light_0003' WHERE light_app.alembic_version.version_num = 'light_0002';

-- Grants from empty to light_0003

GRANT USAGE ON SCHEMA "light_app" TO "review_runtime";

GRANT USAGE ON SEQUENCE "light_app"."application_audit_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "light_app"."member_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "light_app"."role_id_seq" TO "review_runtime";

GRANT USAGE ON SEQUENCE "light_app"."xinjing_identity_id_seq" TO "review_runtime";

GRANT SELECT ON TABLE "light_app"."alembic_version" TO "review_runtime";

GRANT INSERT ON TABLE "light_app"."application_audit" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "light_app"."login_session" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "light_app"."member" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "light_app"."member_role" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "light_app"."role" TO "review_runtime";

GRANT DELETE, INSERT, SELECT ON TABLE "light_app"."role_permission" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "light_app"."xinjing_identity" TO "review_runtime";

-- Grants from light_0001 to light_0003

GRANT USAGE ON SEQUENCE "light_app"."xinjing_identity_id_seq" TO "review_runtime";

GRANT INSERT, SELECT, UPDATE ON TABLE "light_app"."xinjing_identity" TO "review_runtime";

-- Grants from light_0002 to light_0003
