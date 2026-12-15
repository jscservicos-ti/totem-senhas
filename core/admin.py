from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Empresa, Usuario, Fila, Senha, ConfiguracaoPainel

# Criando uma configuração customizada para o painel de Usuários
class CustomUserAdmin(UserAdmin):
    # Adicionando nossos campos personalizados na tela de edição do painel
    fieldsets = UserAdmin.fieldsets + (
        ('Dados Complementares do Sistema', {'fields': ('empresa', 'cpf', 'data_nascimento', 'perfil')}),
    )
    # Adicionando as colunas extras na tela de listagem
    list_display = ('username', 'first_name', 'last_name', 'empresa', 'perfil', 'is_staff')

# Registrando o Usuário com a nossa nova configuração
admin.site.register(Usuario, CustomUserAdmin)

# Registrando as outras tabelas normalmente
admin.site.register(Empresa)
admin.site.register(Fila)
admin.site.register(Senha)
admin.site.register(ConfiguracaoPainel)