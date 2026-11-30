using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;

namespace ElsFriends {
    static class LocalPlayCompatibility {
        static readonly string[] Replacements={
            "tools/native_support.json",
            "tools/native_support.py",
            "tools/client_compatibility_profiles.json"
        };

        static string Hash(string path) {
            using(var file=File.OpenRead(path))return Program.Hash(file);
        }

        public static string Prepare(string installed) {
            using(var resource=Assembly.GetExecutingAssembly().GetManifestResourceStream("ElsFriends.LocalLaunchCompatibility"))
            using(var bundle=new ZipArchive(resource,ZipArchiveMode.Read)) {
                Dictionary<string,string> stock;
                using(var definition=new StreamReader(bundle.GetEntry("parent.json").Open(),Encoding.UTF8))
                    stock=Program.Json.Deserialize<Dictionary<string,string>>(definition.ReadToEnd());

                // Use the user's complete original startup whenever it has custom client support.
                foreach(var file in stock) {
                    string path=LaunchMode.Under(installed,file.Key);
                    if(!File.Exists(path)||Hash(path)!=file.Value)return installed;
                }

                resource.Position=0;
                string target=Path.Combine(Program.DataRoot,"local-client-compat",Program.Hash(resource));
                var updated=new Dictionary<string,byte[]>();
                var expected=new Dictionary<string,string>(stock);
                foreach(string name in Replacements) {
                    using(var entry=bundle.GetEntry(name).Open())
                    using(var output=new MemoryStream()) {
                        entry.CopyTo(output);
                        updated.Add(name,output.ToArray());
                        output.Position=0;
                        expected[name]=Program.Hash(output);
                    }
                }
                if(Complete(target,expected))return target;
                // Preserve a partially prepared or user-altered cache, and build into a private new directory.
                string working=target+"-"+Guid.NewGuid().ToString("N");
                foreach(var file in expected) {
                    string path=LaunchMode.Under(working,file.Key);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    byte[] replacement;
                    if(updated.TryGetValue(file.Key,out replacement))File.WriteAllBytes(path,replacement);
                    else File.Copy(LaunchMode.Under(installed,file.Key),path);
                    if(Hash(path)!=file.Value)throw new IOException("本地启动组件读取期间发生变化，请重试。");
                }
                if(!Directory.Exists(target)) {
                    try{Directory.Move(working,target);return target;}
                    catch(IOException){if(!Directory.Exists(target))throw;}
                }
                return working;
            }
        }

        static bool Complete(string root,Dictionary<string,string> expected) {
            if(!Directory.Exists(root))return false;
            foreach(var file in expected) {
                string path=LaunchMode.Under(root,file.Key);
                if(!File.Exists(path)||Hash(path)!=file.Value)return false;
            }
            return true;
        }
    }
}

