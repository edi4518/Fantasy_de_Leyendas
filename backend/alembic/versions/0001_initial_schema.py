"""Initial schema for Fantasy de Leyendas (7 core tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=100), nullable=True),
        sa.Column("email", sa.String(length=150), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("nombre", sa.String(length=80), nullable=False),
        sa.Column("apellido", sa.String(length=80), nullable=False),
        sa.Column("team_name", sa.String(length=100), nullable=False),
        sa.Column("rol", sa.String(length=50), nullable=False, server_default="manager"),
        sa.Column("fecha_nacimiento", sa.Date(), nullable=True),
        sa.Column("photo_url", sa.Text(), nullable=True),
        sa.Column("presupuesto", sa.Float(), nullable=False, server_default="150.00"),
        sa.Column("elo_rating", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("partidos_jugados", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("victorias", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("empates", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("derrotas", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("goles_favor", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("goles_contra", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notif_activas", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sonido_activo", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("auth_provider", sa.String(length=20), nullable=False, server_default="local"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_elo_rating", "users", ["elo_rating"], unique=False)

    op.create_table(
        "players",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=120), nullable=False),
        sa.Column("posicion_base", sa.Enum("POR", "DEF", "MC", "DEL", name="posicion_base_enum"), nullable=False),
        sa.Column("posicion_detalle", sa.String(length=60), nullable=False),
        sa.Column("nacionalidad", sa.String(length=80), nullable=False),
        sa.Column("partidos_oficiales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("minutos_jugados", sa.Integer(), server_default="0", nullable=True),
        sa.Column("vallas_invictas", sa.Integer(), server_default="0", nullable=True),
        sa.Column("goles_oficiales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("remates_totales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("asistencias_oficiales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("pases_intentados", sa.Integer(), server_default="0", nullable=True),
        sa.Column("pases_completados", sa.Integer(), server_default="0", nullable=True),
        sa.Column("pases_clave", sa.Integer(), server_default="0", nullable=True),
        sa.Column("regates_intentados", sa.Integer(), server_default="0", nullable=True),
        sa.Column("regates_exitosos", sa.Integer(), server_default="0", nullable=True),
        sa.Column("recuperaciones", sa.Integer(), server_default="0", nullable=True),
        sa.Column("intercepciones", sa.Integer(), server_default="0", nullable=True),
        sa.Column("entradas_exitosas", sa.Integer(), server_default="0", nullable=True),
        sa.Column("duelos_defensivos_totales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("duelos_defensivos_ganados", sa.Integer(), server_default="0", nullable=True),
        sa.Column("ocasiones_creadas", sa.Integer(), server_default="0", nullable=True),
        sa.Column("goles_sin_penal", sa.Integer(), server_default="0", nullable=True),
        sa.Column("distinciones_individuales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("balones_de_oro", sa.Integer(), server_default="0", nullable=True),
        sa.Column("titulos_totales", sa.Integer(), server_default="0", nullable=True),
        sa.Column("goles_sin_penal_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("goles_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("conversion_goles", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_ataque", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("asistencias_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("pases_clave_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("ocasiones_creadas_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_creacion", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("porcentaje_regates", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("precision_pases", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_tecnica", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("porcentaje_duelos_defensivos", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("entradas_exitosas_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("intercepciones_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("recuperaciones_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_defensa", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duelos_ganados_p90", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_fisico", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("distinciones_norm", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("balones_oro_norm", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("titulos_norm", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("rating_palmares", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("precio", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("rating_general", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("media_juego", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_players_posicion_base", "players", ["posicion_base"], unique=False)
    op.create_index("ix_players_precio", "players", ["precio"], unique=False)
    op.create_index("ix_players_media_juego", "players", ["media_juego"], unique=False)

    op.create_table(
        "user_players",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("player_id", sa.Integer(), nullable=False),
        sa.Column("precio_compra", sa.Float(), nullable=False, server_default="0.00"),
        sa.Column("energia", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("partidos_club", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("goles_club", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("vallas_invictas_club", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mvps_club", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rating_promedio", sa.Float(), nullable=False, server_default="0.00"),
        sa.Column("en_club", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("vendido_en", sa.DateTime(), nullable=True),
        sa.Column("partidos_cooldown", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("adquirido_en", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["player_id"], ["players.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "player_id", name="uk_user_player"),
    )
    op.create_index("ix_user_players_user_id", "user_players", ["user_id"], unique=False)

    op.create_table(
        "plantillas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=50), nullable=False, server_default="Mi Alineación Principal"),
        sa.Column("formacion", sa.String(length=10), nullable=False, server_default="1-2-2-1"),
        sa.Column("costo_total", sa.Float(), nullable=False, server_default="0.00"),
        sa.Column("es_activa", sa.Boolean(), server_default=sa.true(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_plantillas_user_id", "plantillas", ["user_id"], unique=False)

    op.create_table(
        "plantilla_jugadores",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("plantilla_id", sa.Integer(), nullable=False),
        sa.Column("user_player_id", sa.Integer(), nullable=False),
        sa.Column("player_id", sa.Integer(), nullable=False),
        sa.Column("es_titular", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("posicion_cancha", sa.String(length=10), nullable=False),
        sa.Column("orden", sa.Integer(), nullable=False, server_default="1"),
        sa.ForeignKeyConstraint(["plantilla_id"], ["plantillas.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_player_id"], ["user_players.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["player_id"], ["players.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plantilla_id", "posicion_cancha", name="uk_plantilla_posicion"),
        sa.UniqueConstraint("plantilla_id", "user_player_id", name="uk_plantilla_user_player"),
    )
    op.create_index("ix_plantilla_jugadores_plantilla_id", "plantilla_jugadores", ["plantilla_id"], unique=False)

    op.create_table(
        "partidos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("local_user_id", sa.Integer(), nullable=False),
        sa.Column("visitante_user_id", sa.Integer(), nullable=True),
        sa.Column("nombre_visitante_ia", sa.String(length=100), nullable=True, server_default="Leyendas Rival"),
        sa.Column("plantilla_local_id", sa.Integer(), nullable=False),
        sa.Column("plantilla_visitante_id", sa.Integer(), nullable=True),
        sa.Column("formacion_local", sa.String(length=10), nullable=False, server_default="1-2-2-1"),
        sa.Column("formacion_visitante", sa.String(length=10), nullable=False, server_default="1-2-2-1"),
        sa.Column("goles_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("goles_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resultado", sa.String(length=20), nullable=False, server_default="empate"),
        sa.Column("variacion_elo_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("variacion_elo_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mvp_nombre", sa.String(length=120), nullable=True),
        sa.Column("mvp_rol", sa.String(length=10), nullable=True),
        sa.Column("mvp_rating", sa.Float(), nullable=True),
        sa.Column("mvp_equipo", sa.String(length=15), nullable=True, server_default="local"),
        sa.Column("posesion_local", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("posesion_visitante", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("tiros_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tiros_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("atajadas_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("atajadas_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("amarillas_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("amarillas_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rojas_local", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rojas_visitante", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seed_simulacion", sa.Integer(), nullable=True),
        sa.Column("fecha_partido", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["local_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["visitante_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plantilla_local_id"], ["plantillas.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["plantilla_visitante_id"], ["plantillas.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("local_user_id", "idempotency_key", name="uk_partido_user_idempotency"),
    )
    op.create_index("ix_partidos_local_user_id", "partidos", ["local_user_id"], unique=False)
    op.create_index("ix_partidos_visitante_user_id", "partidos", ["visitante_user_id"], unique=False)
    op.create_index("ix_partidos_idempotency_key", "partidos", ["idempotency_key"], unique=False)

    op.create_table(
        "eventos_partido",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("partido_id", sa.Integer(), nullable=False),
        sa.Column("minuto", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("segundo", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tipo", sa.String(length=50), nullable=False),
        sa.Column("descripcion", sa.String(length=255), nullable=False),
        sa.Column("equipo", sa.String(length=15), nullable=False, server_default="local"),
        sa.Column("player_id", sa.Integer(), nullable=True),
        sa.Column("jugador_nombre", sa.String(length=120), nullable=True),
        sa.ForeignKeyConstraint(["partido_id"], ["partidos.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["player_id"], ["players.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_eventos_partido_partido_id", "eventos_partido", ["partido_id"], unique=False)


def downgrade() -> None:
    op.drop_table("eventos_partido")
    op.drop_table("partidos")
    op.drop_table("plantilla_jugadores")
    op.drop_table("plantillas")
    op.drop_table("user_players")
    op.drop_table("players")
    op.drop_table("users")
