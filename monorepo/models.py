"""
monorepo/models.py

Database models for the Monorepo External Agent Bridge.
Stores partner registrations and execution logs.
"""

from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()


class ExternalPartner(db.Model):
    """
    Registered external partners who receive agent manifests.
    """
    __tablename__ = "tbl_external_partners"

    id            = db.Column(db.Integer, primary_key=True, autoincrement=True)
    partner_name  = db.Column(db.String(200), nullable=False)
    partner_url   = db.Column(db.String(500), nullable=False)   # base URL of partner API
    api_key       = db.Column(db.String(200), nullable=False)   # secret key we generate
    is_active     = db.Column(db.Boolean, default=True)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id":           self.id,
            "partner_name": self.partner_name,
            "partner_url":  self.partner_url,
            "api_key":      self.api_key,
            "is_active":    self.is_active,
            "created_at":   self.created_at.isoformat(),
        }


class AgentSyncLog(db.Model):
    """
    Tracks every time we push an agent manifest to a partner.
    """
    __tablename__ = "tbl_agent_sync_logs"

    id                 = db.Column(db.Integer, primary_key=True, autoincrement=True)
    partner_id         = db.Column(db.Integer, db.ForeignKey("tbl_external_partners.id"))
    prebuilt_agent_id  = db.Column(db.Integer, nullable=False)
    action             = db.Column(db.String(20), nullable=False)   # "create" | "update" | "delete"
    status             = db.Column(db.String(20), nullable=False)   # "success" | "failed"
    response_code      = db.Column(db.Integer)
    error_message      = db.Column(db.Text)
    synced_at          = db.Column(db.DateTime, default=datetime.utcnow)


class ExecutionLog(db.Model):
    """
    Logs every external task execution request received from a partner.
    """
    __tablename__ = "tbl_execution_logs"

    id                = db.Column(db.Integer, primary_key=True, autoincrement=True)
    partner_id        = db.Column(db.Integer, db.ForeignKey("tbl_external_partners.id"))
    prebuilt_agent_id = db.Column(db.Integer, nullable=False)
    user_query        = db.Column(db.Text)
    config_data       = db.Column(db.JSON)          # configFields data partner sent
    credentials       = db.Column(db.JSON)          # credentials partner sent
    status            = db.Column(db.String(20))    # "success" | "failed" | "auth_error"
    error_message     = db.Column(db.Text)
    result_preview    = db.Column(db.Text)          # first 500 chars of result
    callback_sent     = db.Column(db.Boolean, default=False)
    callback_status   = db.Column(db.Integer)
    executed_at       = db.Column(db.DateTime, default=datetime.utcnow)

