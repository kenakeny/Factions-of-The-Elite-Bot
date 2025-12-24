from sqlalchemy import Column, Integer, BigInteger, String, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime

Base = declarative_base()


class Challenge(Base):
    __tablename__ = 'challenges'
    id = Column(Integer, primary_key=True)
    challenge_id = Column(String(50), unique=True)
    initiator_id = Column(BigInteger, nullable=False)
    target_id = Column(BigInteger, nullable=False)
    challenge_type = Column(String(20))  # duel, quiz, task
    # pending, accepted, completed
    status = Column(String(20), default='pending')
    winner_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime)
    # if finished will have val else nah
    resolved_at = Column(DateTime, nullable=True)
