# build.py
import subprocess
import os
import platform

def get_version():
    if not os.path.exists("version.txt"):
        with open("version.txt", "w") as f:
            f.write("1.0.0")
        return "1.0.0"
    with open("version.txt", "r") as f:
        return f.read().strip()

def increment_version(version):
    parts = version.split('.')
    parts[-1] = str(int(parts[-1]) + 1)
    new_version = ".".join(parts)
    with open("version.txt", "w") as f:
        f.write(new_version)
    return new_version

def build_executable(script, name, is_gui=True):
    print(f"--- Compilando {name} ---")
    
    icon_path = "logo.ico"
    
    pyinstaller_options = [
        "--noconfirm",
        "--onefile",
        f"--name={name}",
    ]

    if is_gui:
        pyinstaller_options.append("--windowed")
    
    if icon_path and os.path.exists(icon_path):
        pyinstaller_options.append(f"--icon={icon_path}")

    data_to_add = [
        "config.py", "strategy.py", "logger.py", ".env", 
        "logo.png", "logo.ico", "version.txt"
    ]

    for data_file in data_to_add:
        if os.path.exists(data_file):
            pyinstaller_options.append(f"--add-data={data_file}:.")
        else:
            print(f"Advertencia: No se encontró '{data_file}'.")

    try:
        import dateparser
        dateparser_path = os.path.join(os.path.dirname(dateparser.__file__), "data")
        if os.path.exists(dateparser_path):
            pyinstaller_options.append(f"--add-data={dateparser_path}{os.pathsep}dateparser/data")
    except ImportError:
        print("Advertencia: 'dateparser' no encontrado.")

    command = ["pyinstaller"] + pyinstaller_options + [script]
    
    print("Comando de PyInstaller a ejecutar:")
    print(f"==> {' '.join(command)}")

    try:
        subprocess.run(command, check=True, shell=True)
        print("\n" + "*"*50)
        print(f"¡ÉXITO! El ejecutable se ha creado en: {os.path.join(os.getcwd(), 'dist', f'{name}.exe')}")
        print("*"*50 + "\n")
        return True
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"Error durante la compilación de {name}: {e}")
        return False

if __name__ == "__main__":
    print("Iniciando el proceso de compilación...")
    
    version = get_version()
    print(f"Versión actual: {version}")

    gui_name = f"BinanceBot_GUI_v{version}"
    cli_name = f"BinanceBot_CLI_v{version}"

    # Compilar ambas versiones
    gui_success = build_executable("gui.py", gui_name, is_gui=True)
    cli_success = build_executable("main.py", cli_name, is_gui=False)

    # Incrementar versión solo si ambas compilaciones fueron exitosas
    if gui_success and cli_success:
        new_version = increment_version(version)
        print(f"Versión incrementada a: {new_version}")
    else:
        print("No se incrementará la versión debido a errores en la compilación.")
