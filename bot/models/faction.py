from sqlalchemy import Column, Integer, BigInteger, String, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime

Base = declarative_base()


class Faction(Base):
    __tablename__ = 'factions'
    id = Column(Integer, primary_key=True)
    faction_type = Column(String(20), nullable=False)
    guild_id = Column(BigInteger, nullable=False)
    faction_pts=Column(Integer, default=1000)
    member_count = Column(Integer, default=0)
    level = Column(Integer, default=1)