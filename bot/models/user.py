from sqlalchemy import Column, Integer, BigInteger, String, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime
Base = declarative_base()


class User(Base):
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False)
    # Ok so this is just server id
    guild_id = Column(BigInteger, nullable=False)
    faction = Column(String(20), nullable=True)  # the suit
    balance = Column(Integer, default=0)

    # Stats
    wins = Column(Integer, default=0)
    losses = Column(Integer, default=0)
    challenges_completed = Column(Integer, default=0)
