from django.urls import path
from django.contrib.auth import views as auth_views
from . import views

urlpatterns = [

    # Rota "Inteligente": Verifica o perfil e redireciona para o lugar certo
    path('', views.inicio, name='inicio'),

    # --- AUTENTICAÇÃO ---
    path('login/', auth_views.LoginView.as_view(template_name='login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(next_page='/login/'), name='logout'),
    path('alterar-senha/', views.alterar_senha, name='alterar_senha'),

    # Totem
    path('totem/', views.totem, name='totem'),
    path('api/gerar-senha/', views.gerar_senha, name='gerar_senha'),
    
    # Atendimento (Guichê / Recepção)
    path('chamada/', views.chamada_senhas, name='chamada_senhas'),
    path('api/listar-senhas/', views.listar_senhas, name='listar_senhas'),
    path('api/atualizar-senha/', views.atualizar_senha, name='atualizar_senha'),
    
    # Área Médica (Consultório)
    path('medico/', views.area_medico, name='area_medico'),
    path('api/listar-pacientes-medico/', views.listar_pacientes_medico, name='api_pacientes_medico'),

    # Painel da TV
    path('painel/', views.painel, name='painel'),
    path('api/dados-painel/', views.dados_painel, name='dados_painel'),
    
    # Backoffice - Filas
    path('gestao/filas/', views.gestao_filas, name='gestao_filas'),
    path('api/filas/salvar/', views.api_salvar_fila, name='api_salvar_fila'),
    path('api/filas/excluir/', views.api_excluir_fila, name='api_excluir_fila'),

    # Backoffice - Empresas
    path('gestao/empresas/', views.gestao_empresas, name='gestao_empresas'),
    path('api/empresas/salvar/', views.api_salvar_empresa, name='api_salvar_empresa'),
    path('api/empresas/excluir/', views.api_excluir_empresa, name='api_excluir_empresa'),

    # Backoffice - Usuários
    path('gestao/usuarios/', views.gestao_usuarios, name='gestao_usuarios'),
    path('api/usuarios/salvar/', views.api_salvar_usuario, name='api_salvar_usuario'),
    path('api/usuarios/excluir/', views.api_excluir_usuario, name='api_excluir_usuario'),
    path('api/usuarios/resetar-senha/', views.api_resetar_senha, name='api_resetar_senha'),

    # Backoffice - Relatórios
    path('relatorios/', views.relatorios, name='relatorios'),
    path('api/relatorios/gerar/', views.api_gerar_relatorio, name='api_gerar_relatorio'),
]