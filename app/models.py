from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    tag: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="#76E600", nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)


class Part(Base):
    __tablename__ = "parts"
    __table_args__ = (UniqueConstraint("name", "category", name="uq_part_name_category"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    line: Mapped[str] = mapped_column(String(16), default="UNKNOWN", nullable=False)
    spin: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    weight_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    owned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    wishlist: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="wiki", nullable=False)
    wiki_title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    image_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)


class UserPart(Base):
    __tablename__ = "user_parts"
    __table_args__ = (UniqueConstraint("user_id", "part_id", name="uq_user_part"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), nullable=False, index=True)
    owned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    wishlist: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    weight_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    user: Mapped["User"] = relationship()
    part: Mapped["Part"] = relationship()


class Player(Base):
    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    tag: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="#76E600", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)

    tournaments: Mapped[list["Tournament"]] = relationship(back_populates="player")


class Tournament(Base):
    __tablename__ = "tournaments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    player_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, default=date.today, nullable=False)
    format_type: Mapped[str] = mapped_column(String(32), default="3on3", nullable=False)
    placement: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    player: Mapped[Optional["Player"]] = relationship(back_populates="tournaments")

    combos: Mapped[list["DeckCombo"]] = relationship(
        back_populates="tournament",
        cascade="all, delete-orphan",
        order_by="DeckCombo.slot_order",
    )
    rounds: Mapped[list["Round"]] = relationship(
        back_populates="tournament",
        cascade="all, delete-orphan",
        order_by="Round.round_order",
    )


class DeckCombo(Base):
    __tablename__ = "deck_combos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"), nullable=False, index=True)
    slot_order: Mapped[int] = mapped_column(Integer, nullable=False)
    line_type: Mapped[str] = mapped_column(String(16), default="BX_UX", nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)

    tournament: Mapped["Tournament"] = relationship(back_populates="combos")
    parts: Mapped[list["DeckComboPart"]] = relationship(
        back_populates="deck_combo",
        cascade="all, delete-orphan",
    )
    scores: Mapped[list["RoundScore"]] = relationship(
        back_populates="deck_combo",
        cascade="all, delete-orphan",
    )


class DeckComboPart(Base):
    __tablename__ = "deck_combo_parts"
    __table_args__ = (UniqueConstraint("deck_combo_id", "role", name="uq_combo_part_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    deck_combo_id: Mapped[int] = mapped_column(ForeignKey("deck_combos.id"), nullable=False, index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)

    deck_combo: Mapped["DeckCombo"] = relationship(back_populates="parts")
    part: Mapped["Part"] = relationship()


class Round(Base):
    __tablename__ = "rounds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"), nullable=False, index=True)
    round_order: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    is_win: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    opponent: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    tournament: Mapped["Tournament"] = relationship(back_populates="rounds")
    scores: Mapped[list["RoundScore"]] = relationship(
        back_populates="round",
        cascade="all, delete-orphan",
    )


class RoundScore(Base):
    __tablename__ = "round_scores"
    __table_args__ = (UniqueConstraint("round_id", "deck_combo_id", name="uq_round_combo_score"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("rounds.id"), nullable=False, index=True)
    deck_combo_id: Mapped[int] = mapped_column(ForeignKey("deck_combos.id"), nullable=False, index=True)
    taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    given: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    spin_taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    over_taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    burst_taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    xtreme_taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    spin_given: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    over_given: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    burst_given: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    xtreme_given: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    round: Mapped["Round"] = relationship(back_populates="scores")
    deck_combo: Mapped["DeckCombo"] = relationship(back_populates="scores")


class MetaCombo(Base):
    __tablename__ = "meta_combos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    external_id: Mapped[str] = mapped_column(String(180), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    line_type: Mapped[str] = mapped_column(String(16), default="BX_UX", nullable=False)
    blade_type: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    blade_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    blade_alt_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    lock_chip_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    over_blade_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    assist_blade_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    ratchet_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    bit_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    image_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    games: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    wins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    conversion: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    pick_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tier: Mapped[Optional[str]] = mapped_column(String(8), nullable=True, index=True)
    rank: Mapped[int] = mapped_column(Integer, default=9999, nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(32), default="beywatch_wbo", nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)


class MetaSyncInfo(Base):
    __tablename__ = "meta_sync_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_name: Mapped[str] = mapped_column(String(64), default="Beywatch / WBO", nullable=False)
    tournaments_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    entries_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    combo_slots_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_event_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)


class SparringSession(Base):
    __tablename__ = "sparring_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    combo_a: Mapped[str] = mapped_column(String(200), nullable=False)
    combo_b: Mapped[str] = mapped_column(String(200), nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    a_spin: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    a_over: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    a_burst: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    a_xtreme: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    b_spin: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    b_over: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    b_burst: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    b_xtreme: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)


class ClubEvent(Base):
    __tablename__ = "club_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, default=date.today, nullable=False)
    format_type: Mapped[str] = mapped_column(String(24), default="swiss", nullable=False)  # swiss | round_robin
    points_to_win: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)  # active | completed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)

    participants: Mapped[list["ClubEventParticipant"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="ClubEventParticipant.seed",
    )
    matches: Mapped[list["ClubMatch"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="ClubMatch.round_num, ClubMatch.table_num",
    )


class ClubEventParticipant(Base):
    __tablename__ = "club_event_participants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("club_events.id"), nullable=False, index=True)
    player_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id"), nullable=True, index=True)
    player_name: Mapped[str] = mapped_column(String(80), nullable=False)
    player_color: Mapped[str] = mapped_column(String(16), default="#76E600", nullable=False)
    seed: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    event: Mapped["ClubEvent"] = relationship(back_populates="participants")


class ClubMatch(Base):
    __tablename__ = "club_matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("club_events.id"), nullable=False, index=True)
    round_num: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    table_num: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    participant_a_id: Mapped[int] = mapped_column(ForeignKey("club_event_participants.id"), nullable=False)
    participant_b_id: Mapped[Optional[int]] = mapped_column(ForeignKey("club_event_participants.id"), nullable=True)
    score_a: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    score_b: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    winner_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_bye: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    completed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    event: Mapped["ClubEvent"] = relationship(back_populates="matches")
