from PyInstaller.utils.hooks import collect_data_files

# Forge supplies its own web build. Include all the other package resources.
datas = collect_data_files("chaathans", excludes=["web/**"])
